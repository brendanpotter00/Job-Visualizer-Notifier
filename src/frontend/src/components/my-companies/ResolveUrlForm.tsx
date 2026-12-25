import { useState, type FormEvent } from 'react';
import Box from '@mui/material/Box';
import Button from '@mui/material/Button';
import CircularProgress from '@mui/material/CircularProgress';
import Stack from '@mui/material/Stack';
import TextField from '@mui/material/TextField';
import {
  classifyCompanyInput,
  COMPANY_NAME_MAX_CHARS,
} from '../../features/userCompanies/companyInput';

/**
 * What a value over the cap is told, and it has to be an INSTRUCTION rather than a
 * measurement. The server's own refusal is a raw Pydantic 422 reading "String should
 * have at most 60 characters", which is true, arrives after a round-trip, and tells
 * nobody what to do next. The thing to do next is paste a link.
 */
const TOO_LONG_FOR_A_NAME =
  'That’s too long to be a company name — paste the link to their careers page instead.';

interface ResolveUrlFormProps {
  /** Called with the trimmed URL. Never called while busy or with an empty value. */
  onSubmit: (url: string) => void;
  /**
   * The add is in flight.
   */
  busy: boolean;
  /**
   * Refuse the submit outright — today, the caller has no adds left this month.
   *
   * SEPARATE from `busy`, because it is a different kind of "no". `busy` is
   * transient ("wait, this is running") and re-enables itself; this one does not
   * change until the 1st, and the counter above the form is its whole explanation.
   * The FIELD stays editable on purpose: someone can still paste and read a URL
   * they are queuing up for next month, and disabling the input would look like
   * the page was broken rather than the allowance spent.
   *
   * It is a courtesy, never the control. The server refuses over quota regardless
   * of what this button does — see the 422 `monthly_limit_reached`.
   */
  disabled?: boolean;
  /**
   * Accept a typed company NAME as well as a URL — label, placeholder and helper
   * text all change with it.
   *
   * A prop rather than reading the flag here, so this component stays a dumb
   * input and the page owns which of the two submit paths a value takes. OFF
   * renders exactly the URL-only wording that shipped before, which matters
   * because the wording is a promise: with the server flag off a typed name is
   * a 503, so the box must not invite one.
   */
  allowName?: boolean;
}

/**
 * The careers-URL input, and the ONLY action in the add flow.
 *
 * Submitting is wired through a real `<form>` so Enter works for free rather
 * than needing a keydown handler. The field keeps its value while the add is in
 * flight (disabled, not cleared) so a failed URL can be edited and retried
 * instead of retyped.
 *
 * ONE PRESS, ONE OUTCOME: it adds the company, or fails and says why. The label must never
 * promise a read-only check, because a URL with no supported board behind it goes straight
 * into a paid one-time discovery.
 *
 * The helper says only WHAT TO PASTE. Longer help under a one-line input gets skipped.
 *
 * NO SPEND SENTENCE under the button, by the owner's decision of 2026-09-02. Read
 * `src/frontend/AGENTS.md` before adding one back.
 */
export function ResolveUrlForm({
  onSubmit,
  busy,
  disabled = false,
  allowName = false,
}: ResolveUrlFormProps) {
  const [value, setValue] = useState('');
  const [tooLong, setTooLong] = useState(false);

  const trimmed = value.trim();
  const canSubmit = trimmed.length > 0 && !busy && !disabled;

  /**
   * THE LIMIT FOLLOWS THE CLASSIFICATION, NOT THE FIELD.
   *
   * One box takes two kinds of value with two different ceilings: a URL may be 2048
   * characters and a name may be 60, and the field cannot know which it is holding
   * until the press. So the `maxLength` stays at the URL's ceiling — truncating a
   * pasted link at 60 would be far worse than any error message — and the name's cap
   * is checked HERE, at submit, on the value we have just classified.
   *
   * Before the request, deliberately. Sending it would spend a paid Browserbase
   * search on an input we can already tell is invalid, and buy back a raw Pydantic
   * 422 the user cannot act on. The server keeps its own cap; that is the real
   * enforcement and this is only the part that is kind about it.
   *
   * Gated on `allowName`, because with the flag off nothing is a name — every value
   * goes to the URL path exactly as it did before the name box existed.
   */
  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canSubmit) return;
    if (allowName) {
      const classified = classifyCompanyInput(trimmed);
      if (
        classified.kind === 'name' &&
        classified.name.length > COMPANY_NAME_MAX_CHARS
      ) {
        setTooLong(true);
        return;
      }
    }
    setTooLong(false);
    onSubmit(trimmed);
  };

  return (
    <Box component="form" onSubmit={handleSubmit} noValidate>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} alignItems="flex-start">
        <TextField
          fullWidth
          label={allowName ? 'Company name or careers page link' : 'Careers page link'}
          placeholder={allowName ? 'e.g. Stripe, or stripe.com/jobs' : 'e.g. stripe.com/jobs'}
          value={value}
          onChange={(event) => {
            setValue(event.target.value);
            // The complaint is about a value that no longer exists the moment it is
            // edited. Left up, it would sit under a field the user has already fixed.
            setTooLong(false);
          }}
          disabled={busy}
          error={tooLong}
          // THE ONE RULE THE PRODUCT CANNOT YET ENFORCE, so it has to be written down.
          // `_NEVER_MATCH_DOMAINS` (company_name_match.py) does hold linkedin.com and
          // indeed.com, but it is a DENYLIST consulted on the wrong rung — it is the "is
          // this already a public company" guess, not a submit-time refusal — and it
          // misses dice.com, monster.com and hiring.cafe anyway. So an aggregator URL
          // resolves, finds no board, reaches `no_ats_detected`, and `no_ats_detected` is
          // precisely the reason the add endpoint routes into PAID discovery: a headless
          // browser session, an LLM call, and one of the user's monthly adds.
          //
          // "not LinkedIn or Indeed" is here ONLY because nothing else in the app says
          // it. The how-to that was going to — three steps in the empty state, plus a
          // video slot that never got a video — went when the form started taking a
          // company name and the steps stopped describing the flow. This clause is now
          // the last statement of this rule anywhere in the app.
          helperText={
            tooLong
              ? TOO_LONG_FOR_A_NAME
              : allowName
                ? 'Type the company’s name, or paste the link to their own careers page — not LinkedIn or Indeed. Any page of their job list works.'
                : 'Paste the link to the company’s own careers page, not LinkedIn or Indeed. Any page of their job list works.'
          }
          slotProps={{
            htmlInput: {
              'aria-label': allowName
                ? 'Company name or careers page link'
                : 'Careers page link',
              // The URL ceiling, and it stays that for every value. A name over its
              // own (much shorter) cap is REFUSED at submit rather than truncated
              // here — see `handleSubmit`. Truncating would silently search for
              // something the user did not type.
              maxLength: 2048,
            },
          }}
        />
        <Button
          type="submit"
          variant="contained"
          disabled={!canSubmit}
          sx={{ mt: { xs: 0, sm: 1 }, flexShrink: 0 }}
          startIcon={busy ? <CircularProgress size={16} color="inherit" /> : undefined}
        >
          {busy ? 'Adding…' : 'Add company'}
        </Button>
      </Stack>

    </Box>
  );
}
