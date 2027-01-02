// THE GATE. Four sessions, one question each, and the same assertion behind all of
// them: **the frame is continuously on screen from the moment it first appears until
// the server says the session is over.** A gap is a failure, and the failure message
// names the closer that caused it and the millisecond it fired.
//
// This exists because the live view has now been declared fixed twice and was not.
// Both times the reasoning was sound and the evidence was a person describing a
// screen. A unit test could not have caught either one: they were about a real
// cross-origin iframe, a real `postMessage`, and the real gap between two fulfilled
// polls — three things jsdom does not have.
//
// $0. No Browserbase session is opened; see `standin.ts` for what is faked and why.

import { test, expect } from '../../shared/playwright/fixtures';
import {
  instrument,
  gapsBeforeEnd,
  everPresent,
  absentFrom,
  presentRunsAfter,
  waitForLine,
  type Gap,
  type LogLine,
  type Recorder,
  type Sample,
} from '../timeline';
import {
  serveStandIn,
  standInUrl,
  scriptListEndpoint,
  type ScriptHandle,
  type SessionScript,
} from '../standin';

const ADD_COMPANIES = '/add-companies';

/**
 * The shape of a real run, compressed only where compression cannot change the answer.
 *
 * Measured against the owner's stack: the session is created, the URL is published
 * before the capture child even spawns, and the browser dies ~31s later when
 * `_capture_main.py` calls `browser.close()`. The URL therefore reaches the first poll
 * a second or two in, and the frame should be watchable for the rest of it.
 */
const URL_AT_MS = 2_000;
const RETRACT_AT_MS = 26_000;
/** For a session that the test ends itself, or that is still open when the test ends. */
const NEVER_MS = 10 * 60_000;
/** How long after the page heard of the end we keep watching: longer than one poll. */
const TAIL_MS = 6_000;
/** For one line of the page's log. Long, because only a broken page should reach it. */
const LINE_TIMEOUT_MS = 60_000;

interface Verdict {
  recorder: Recorder;
  samples: Sample[];
}

async function openSession(
  page: import('@playwright/test').Page,
  script: SessionScript
): Promise<{ recorder: Recorder; handle: ScriptHandle }> {
  const recorder = await instrument(page);
  await serveStandIn(page);
  const handle = await scriptListEndpoint(page, script);
  await page.goto(ADD_COMPANIES);
  recorder.startClock(await handle.started);
  return { recorder, handle };
}

/** Watch until the page has heard that the session is over, and a little longer. */
async function runSession(
  page: import('@playwright/test').Page,
  script: SessionScript
): Promise<Verdict & { heardAt: number }> {
  const { recorder } = await openSession(page, script);
  const heard = await waitForLine(
    recorder,
    (l) => l.event === 'closer-fired' && l.fields.which === 'server-retraction',
    script.retractAtMs + LINE_TIMEOUT_MS
  );
  await page.waitForTimeout(TAIL_MS);
  return { recorder, samples: await recorder.samples(), heardAt: heard.at };
}

/** The payloads that reached the page after `at` and still carried the URL. */
function payloadsAfter(recorder: Recorder, at: number): LogLine[] {
  return recorder.lines.filter((l) => l.event === 'lease-rearmed' && l.at > at);
}

/**
 * Did the next payload bring the frame back? Counted in payloads, not milliseconds: on a
 * busy machine the payload itself is late, and that is not the frame's fault.
 */
function backWithNextPayload(recorder: Recorder, gap: Gap): boolean {
  const following = payloadsAfter(recorder, gap.from)[1];
  return gap.to !== null && (following === undefined || gap.to < following.at);
}

/**
 * The one assertion. Everything else in this file is scenario setup.
 *
 * `until` is the moment the SERVER retracted the URL. Before it, a browser really was
 * open and there was really something to watch, so an absent frame is the bug — no
 * matter which closer took it away or how briefly.
 */
function assertContinuous(
  v: Verdict,
  until: number,
  allowed: (gap: Gap) => boolean = () => false
): void {
  const report = v.recorder.report(v.samples);
  expect(everPresent(v.samples), `the frame never appeared at all\n${report}`).toBe(true);

  const gaps = gapsBeforeEnd(v.samples, until).filter((gap) => !allowed(gap));
  if (gaps.length > 0) {
    const first = gaps[0];
    const closer = v.recorder.closerNear(first.from);
    const which = closer ? `${closer.fields.which} (sticky=${closer.fields.sticky})` : 'UNKNOWN';
    throw new Error(
      `The live view went blank while the session was still open.\n` +
        `  first gap: ${first.durationMs}ms from t=${first.from}ms` +
        `${first.to === null ? ' (never came back)' : ` to t=${first.to}ms`}\n` +
        `  gaps total: ${gaps.length}\n` +
        `  CLOSER THAT FIRED: ${which}` +
        `${closer ? ` at t=${closer.at}ms` : ''}\n\n${report}`
    );
  }
}

test.describe('LV-01 a healthy session', () => {
  test('the frame is on screen for the whole session, then goes when the server says so', async ({
    signedInPage,
  }) => {
    const v = await runSession(signedInPage, {
      urlAtMs: URL_AT_MS,
      retractAtMs: RETRACT_AT_MS,
      liveViewUrl: standInUrl(),
    });
    assertContinuous(v, RETRACT_AT_MS);
    // ...and it must really go. A frame that outlives its session paints Browserbase's
    // "Debugging connection was closed" into our layout, which is the failure the
    // closers exist to prevent.
    expect(
      absentFrom(v.samples, v.heardAt + 500),
      `the frame was still mounted after the page heard that the URL was retracted\n${v.recorder.report(v.samples)}`
    ).toBe(true);
  });
});

test.describe('LV-02 the hosted frame posts a transient disconnect', () => {
  test('a socket blip does not end a session that is still running', async ({ signedInPage }) => {
    // The frame says `browserbase-disconnected` 1.2s after it loads and then carries
    // on painting — an early reconnect, a target swap, a renderer change. The server
    // keeps carrying the URL, which is the evidence that the browser is still there.
    const v = await runSession(signedInPage, {
      urlAtMs: URL_AT_MS,
      retractAtMs: RETRACT_AT_MS,
      liveViewUrl: standInUrl({ blipAfterMs: 1_200 }),
    });
    // The tolerance is ONE POLL, because that is exactly what recovery costs: the frame
    // comes back on the next payload that still carries the URL. Anything longer is the
    // closer being sticky, which was the bug: that gap measured 21.9s and never closed.
    assertContinuous(v, RETRACT_AT_MS, (gap) => backWithNextPayload(v.recorder, gap));
  });
});

test.describe('LV-03 one slow poll', () => {
  test('a poll slower than the trust lease costs a blink, not the session', async ({
    signedInPage,
  }) => {
    // 13.5s with no fulfilled payload is longer than LIVE_VIEW_TRUST_MS (12s), so the
    // lease genuinely expires — that is correct and this test does not fight it. What
    // it pins is the half that was a bug: expiry is SOFT, so the payload that finally
    // lands puts the frame back.
    const { recorder } = await openSession(signedInPage, {
      urlAtMs: URL_AT_MS,
      retractAtMs: NEVER_MS,
      liveViewUrl: standInUrl(),
      slowPoll: { afterMs: 6_000, delayMs: 13_500 },
    });
    const expired = await waitForLine(
      recorder,
      (l) => l.event === 'closer-fired' && l.fields.which === 'lease',
      LINE_TIMEOUT_MS
    );
    // The slow poll's answer puts the frame back, and it is still there at the next one.
    const following = await waitForLine(
      recorder,
      (l) => l === payloadsAfter(recorder, expired.at)[1],
      LINE_TIMEOUT_MS
    );
    const samples = await recorder.samples();
    const report = recorder.report(samples);
    expect(everPresent(samples), `the frame never appeared\n${report}`).toBe(true);
    const gaps = gapsBeforeEnd(samples, following.at);
    expect(gaps, `not one single blank\n${report}`).toHaveLength(1);
    expect(
      backWithNextPayload(recorder, gaps[0]),
      `the frame did not recover when the slow poll landed\n${report}`
    ).toBe(true);
  });
});

/**
 * The two ways a session really ends, and they differ only in how late the server's own
 * null is. Both hang the retraction off the OBSERVED disconnect rather than a clock,
 * because that is how the backend does it: `on_live_view_closed` fires in the `finally`
 * that runs once the capture child has exited, i.e. a beat after `browser.close()` killed
 * the frame's socket.
 */
async function endingSession(
  page: import('@playwright/test').Page,
  serverLagMs: number
): Promise<{ v: Verdict; disconnectAt: number }> {
  const { recorder, handle } = await openSession(page, {
    urlAtMs: URL_AT_MS,
    // The retraction that matters is the one `retractIn` schedules below.
    retractAtMs: NEVER_MS,
    liveViewUrl: standInUrl({ dieAfterMs: 18_000 }),
  });
  const line = await waitForLine(
    recorder,
    (l) => l.event === 'closer-fired' && l.fields.which === 'postMessage',
    LINE_TIMEOUT_MS
  );
  handle.retractIn(serverLagMs);
  await page.waitForTimeout(serverLagMs + 14_000);
  return { v: { recorder, samples: await recorder.samples() }, disconnectAt: line.at };
}

test.describe('LV-04 the session genuinely ends, and the server says so promptly', () => {
  test('the frame goes at the disconnect and does not come back', async ({ signedInPage }) => {
    const { v, disconnectAt } = await endingSession(signedInPage, 800);
    const report = v.recorder.report(v.samples);
    expect(everPresent(v.samples), `the frame never appeared\n${report}`).toBe(true);
    assertContinuous(v, disconnectAt - 500);
    expect(
      absentFrom(v.samples, disconnectAt + 1_500),
      `the frame outlived a genuine disconnect — the dead-iframe case the closers exist ` +
        `to prevent\n${report}`
    ).toBe(true);
  });
});

test.describe('LV-05 the session ends and the server is a poll behind', () => {
  test('the frame does not come back, however late the server is', async ({ signedInPage }) => {
    // THE OWNER'S "IT CAME IN AND OUT", scripted. This is the one scenario in the file
    // that reproduces it, and it used to be written down as a price worth paying.
    //
    // The shape: the session genuinely ends, the frame says so, and the server's null is
    // structurally at least one poll behind it (see LIVE_VIEW_TRUST_MS). So a payload
    // still carrying the URL lands in between — and that payload was FETCHED BEFORE the
    // socket died, which is exactly why it still carries it. Treating it as evidence the
    // browser is open remounts the iframe onto a session that is already dead: a blank
    // white box for the moment before the frame gives up again.
    //
    // Measured on a real capture (`--live`, artifacts 20260905T005925Z): frame gone at
    // t=41036ms, BACK 77ms later, painting nothing for 807ms, then gone for good. Real
    // page → gone → white flash → gone. The percentage that run scored was 87%.
    //
    // So: zero re-appearances. A disconnect from a frame that has been up longer than a
    // poll interval is the ending it says it is (`LIVE_VIEW_FRAME_SETTLE_MS`); the grace
    // that lets a payload disprove one is for a frame still connecting, which is LV-02.
    const { v, disconnectAt } = await endingSession(signedInPage, 6_000);
    const report = v.recorder.report(v.samples);
    expect(everPresent(v.samples), `the frame never appeared\n${report}`).toBe(true);
    assertContinuous(v, disconnectAt - 500);

    const back = presentRunsAfter(v.samples, disconnectAt + 300);
    expect(
      back.length,
      `the frame came back ${back.length} time(s) after a genuine disconnect — a remount ` +
        `onto a dead session is a blank box, which is the blink this gate exists for\n${report}`
    ).toBe(0);
    for (const run of back) {
      expect(
        run.durationMs,
        `the frame sat on a dead session for ${run.durationMs}ms from t=${run.from}ms\n${report}`
      ).toBeLessThan(4_000);
    }
    expect(
      absentFrom(v.samples, disconnectAt + 12_000),
      `the frame never settled after the session ended\n${report}`
    ).toBe(true);
  });
});
