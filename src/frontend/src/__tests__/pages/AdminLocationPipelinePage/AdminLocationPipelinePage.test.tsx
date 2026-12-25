import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AdminLocationPipelinePage } from '../../../pages/AdminLocationPipelinePage/AdminLocationPipelinePage';

describe('AdminLocationPipelinePage', () => {
  it('advances the stage counter with the step-forward control', async () => {
    const user = userEvent.setup();
    render(<AdminLocationPipelinePage />);
    await user.click(screen.getByRole('button', { name: /step forward/i }));
    expect(screen.getByText(/Stage 2 \/ 7/)).toBeInTheDocument();
  });

  it('dims/skips the LLM, floor and canonicalize nodes on the cache-HIT branch', async () => {
    const user = userEvent.setup();
    const { container } = render(<AdminLocationPipelinePage />);
    await user.click(screen.getByRole('combobox'));
    await user.click(await screen.findByRole('option', { name: /cache hit/i }));

    // HIT path is [0,1,2,6]: step to persist (3 advances from raw).
    const forward = screen.getByRole('button', { name: /step forward/i });
    for (let i = 0; i < 3; i++) await user.click(forward);

    // Stages 3 (LLM), 4 (floor), 5 (canonicalize) are not on the path → skipped.
    const skipped = container.querySelectorAll('[data-stage-state="skipped"]');
    expect(skipped).toHaveLength(3);

    // The visited stages render as done/active (raw/normalize/tier1 done, persist active).
    const done = container.querySelectorAll('[data-stage-state="done"]');
    expect(done).toHaveLength(3);
    const active = container.querySelectorAll('[data-stage-state="active"]');
    expect(active).toHaveLength(1);
  });

  it('reaches a done terminal state on the MISS example: rows fill, done pill + outcome note show', async () => {
    const user = userEvent.setup();
    render(<AdminLocationPipelinePage />);

    // Default example is the MISS multi-location run; step the full 7-stage path.
    const forward = screen.getByRole('button', { name: /step forward/i });
    for (let i = 0; i < 6; i++) await user.click(forward);

    // A persisted row string is now visible (rows only render on a done run).
    expect(screen.getByText('Austin, TX, US')).toBeInTheDocument();
    // The status pill flips to done.
    expect(screen.getByText('status: done')).toBeInTheDocument();
    // The terminal outcome note appears.
    expect(
      screen.getByText(/Two cities → two canonical rows; position 0 is the primary location\./)
    ).toBeInTheDocument();
  });

  it('shows a normal stage In→Out detail on the MISS example normalize stage', async () => {
    const user = userEvent.setup();
    render(<AdminLocationPipelinePage />);

    // Default MISS example, step once to the normalize stage.
    await user.click(screen.getByRole('button', { name: /step forward/i }));

    expect(screen.getByText('"austin, tx, usa; atlanta, ga, usa"')).toBeInTheDocument();
  });
});
