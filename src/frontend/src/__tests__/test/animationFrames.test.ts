import { expect, it, vi } from 'vitest';

// A store or a component holds on to the real function, and can ask for a frame while
// a test has fake timers on. In this order: the second test needs what the first left.
const ask = window.requestAnimationFrame.bind(window);

it('asks for a frame while timers are fake', () => {
  vi.useFakeTimers();
  ask(() => {});
  vi.useRealTimers();
});

it('still gets frames in the next test', async () => {
  const frame = new Promise((resolve) => ask(() => resolve('ran')));
  const late = new Promise((resolve) => setTimeout(() => resolve('never ran'), 1000));
  expect(await Promise.race([frame, late])).toBe('ran');
});
