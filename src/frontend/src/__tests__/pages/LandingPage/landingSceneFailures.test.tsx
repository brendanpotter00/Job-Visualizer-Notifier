// What a visitor keeps when the landing page's 3D scene loses a logo, or fails as a whole. The page and
// the canvas are real; the graphics card, the physics and the downloads are pretend.
import { describe, it, expect, vi, beforeEach, afterEach, type MockInstance } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import { _roots } from '@react-three/fiber';
import type { Mesh, MeshLambertMaterial } from 'three';
import { ErrorBoundary } from '../../../components/shared/ErrorBoundary';
import { LANDING_CONTENT } from '../../../pages/LandingPage/content';
import {
  CONSTRAINED_BODY_COUNT,
  DESKTOP_BODY_COUNT,
} from '../../../pages/LandingPage/prototypes/shared3d/experienceTier';

const physics = vi.hoisted(() => ({ isBroken: false }));
const pageLoad = vi.hoisted(() => ({ number: 0 }));

vi.mock('../../../pages/LandingPage/prototypes/shared3d/detectWebGL', () => ({
  detectWebGLSupport: () => true,
}));
// Own file names for every test, because the 3D library keeps loaded files until the process ends.
vi.mock('../../../pages/LandingPage/prototypes/shared3d/logoRoster', async (importOriginal) => {
  const { selectLogoRoster } =
    await importOriginal<
      typeof import('../../../pages/LandingPage/prototypes/shared3d/logoRoster')
    >();
  return {
    selectLogoRoster: (...args: Parameters<typeof selectLogoRoster>) =>
      selectLogoRoster(...args).map((entry) => ({
        ...entry,
        logoUrl: `${entry.logoUrl}?load=${pageLoad.number}`,
      })),
  };
});
vi.mock('@react-three/rapier', () => ({
  Physics: ({ children }: { children: React.ReactNode }) => {
    if (physics.isBroken) throw new Error('The physics did not start');
    return children;
  },
  RigidBody: ({ children }: { children: React.ReactNode }) => children,
  BallCollider: () => null,
  CuboidCollider: () => null,
  useAfterPhysicsStep: () => {},
}));

/** Answers whatever three asks a graphics context, and draws nothing. */
function pretendWebGL(canvas: HTMLCanvasElement) {
  const answers: Record<string, unknown> = {
    canvas,
    drawingBufferWidth: 1200,
    drawingBufferHeight: 600,
    getContextAttributes: () => ({}),
    getShaderPrecisionFormat: () => ({ precision: 23, rangeMin: 127, rangeMax: 127 }),
    getSupportedExtensions: () => [],
    getExtension: () => null,
    getProgramParameter: () => 0,
    getShaderParameter: () => 1,
    getProgramInfoLog: () => '',
    getShaderInfoLog: () => '',
    getError: () => 0,
    isContextLost: () => false,
  };
  const names = new Map<string, number>();
  return new Proxy(answers, {
    get(target, name: string) {
      if (name in target) return target[name];
      if (name === 'getParameter') {
        return (parameter: number) => {
          if (parameter === names.get('VERSION')) return 'WebGL 2.0';
          if (parameter === names.get('SCISSOR_BOX') || parameter === names.get('VIEWPORT')) {
            return [0, 0, 1200, 600];
          }
          return 16;
        };
      }
      if (/^[A-Z]/.test(name)) {
        if (!names.has(name)) names.set(name, names.size + 1);
        return names.get(name);
      }
      return () => ({});
    },
  });
}

/** Lets every image arrive, except the logos of the scene that `fails` picks. */
function serveLogos(fails: (index: number) => boolean) {
  let count = 0;
  vi.spyOn(HTMLImageElement.prototype, 'src', 'set').mockImplementation(function (
    this: HTMLImageElement,
    url: string
  ) {
    const outcome = url.includes('?load=') && fails(count++) ? 'error' : 'load';
    setTimeout(() => this.dispatchEvent(new Event(outcome)));
  });
}

/** A fresh page load: nothing is left from the test before, neither loaded logos nor reports. */
async function openLandingPage() {
  vi.resetModules();
  pageLoad.number += 1;
  const { renderWithProviders } = await import('../../../test/testUtils');
  const { GravityPrototype } =
    await import('../../../pages/LandingPage/prototypes/GravityPrototype/GravityPrototype');
  renderWithProviders(
    <ErrorBoundary>
      <GravityPrototype content={LANDING_CONTENT} />
    </ErrorBoundary>,
    { initialEntries: ['/'] }
  );
}

/** For each tile in the scene, whether its face shows a picture. */
function tilesWithPicture(): boolean[] {
  const tiles: boolean[] = [];
  for (const [canvas, root] of _roots) {
    if (!(canvas as HTMLCanvasElement).isConnected) continue;
    root.store.getState().scene.traverse((object) => {
      if (!(object as Mesh).isMesh) return;
      const sides = (object as Mesh).material as MeshLambertMaterial[];
      tiles.push(sides.some((side) => side.map !== null));
    });
  }
  return tiles;
}

function expectUsablePage() {
  expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument();
  expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
    LANDING_CONTENT.hero.headline
  );
  const [browseJobs] = screen.getAllByRole('link', { name: LANDING_CONTENT.ctas.primary.label });
  expect(browseJobs).toHaveAttribute('href', '/jobs');
}

let logged: MockInstance<typeof console.error>;

beforeEach(() => {
  physics.isBroken = false;
  logged = vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(private readonly onResize: () => void) {}
      observe() {
        setTimeout(this.onResize);
      }
      unobserve() {}
      disconnect() {}
    }
  );
  vi.spyOn(window.navigator, 'hardwareConcurrency', 'get').mockReturnValue(12);
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(
    new DOMRect(0, 0, 1200, 600)
  );
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function (
    this: HTMLCanvasElement
  ) {
    return pretendWebGL(this) as never;
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('the landing page with a 3D scene', () => {
  it.each([
    ['no logo fails', () => false, 0],
    ['one logo fails', (index: number) => index === 3, 1],
    ['several logos fail', (index: number) => index % 10 === 0, 8],
    ['every logo fails', () => true, DESKTOP_BODY_COUNT],
  ])('keeps the page and every tile when %s', async (_what, fails, plainFaces) => {
    serveLogos(fails);
    await openLandingPage();

    await waitFor(() => expect(tilesWithPicture()).toHaveLength(DESKTOP_BODY_COUNT));
    expect(tilesWithPicture().filter((hasPicture) => !hasPicture)).toHaveLength(plainFaces);
    expectUsablePage();
    const reports = logged.mock.calls.filter(([text]) =>
      /company logo .* failed/.test(String(text))
    );
    expect(reports).toHaveLength(plainFaces > 0 ? 1 : 0);
  });

  it('shows the plain logo grid instead when the scene fails', async () => {
    physics.isBroken = true;
    serveLogos(() => false);
    await openLandingPage();

    const grid = await screen.findByLabelText('Companies tracked by onesecondswe');
    expect(within(grid).getAllByRole('img')).toHaveLength(CONSTRAINED_BODY_COUNT);
    expectUsablePage();
    expect(logged).toHaveBeenCalledWith(
      'Error caught by boundary:',
      expect.objectContaining({ message: 'The physics did not start' }),
      expect.anything()
    );
  });

  it('leaves an empty space, not the error screen, where a part fails that the page can do without', () => {
    const Broken = () => {
      throw new Error('broken');
    };
    const onError = vi.fn();
    const { container } = render(
      <ErrorBoundary onError={onError}>
        <Broken />
      </ErrorBoundary>
    );

    expect(container).toBeEmptyDOMElement();
    expect(onError).toHaveBeenCalledOnce();
  });
});
