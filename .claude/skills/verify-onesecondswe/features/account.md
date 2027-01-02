# Account / Auth — `/account` (`ROUTES.ACCOUNT`)

The account page and the sign-in entry point. `request_sign_in` maps the prompt
path; to be signed in, use `signIn(page, 'user')`, never this tool.

Page: `src/frontend/src/pages/AccountPage/AccountPage.tsx`.
Auth: `src/frontend/src/features/auth/useAuth.ts` (`login` = `loginWithRedirect` / Google
One-Tap).

## Sub-features

- **Sign-in prompt** — `request_sign_in` triggers `useAuth().login()`. **No token ever
  reaches the agent.**
- **Account view** — once signed in, the page shows the signed-in
  user's profile.

## How to get to it (user POV)

Sidebar / app-bar account entry, route `/account`. Signed-out visitors get the sign-in
prompt; signed-in visitors get their account view.

## Driving it with WebMCP

- **Smoke the prompt path (Tier-3):**
  ```ts
  const r = await call(page, 'request_sign_in');         // { prompted: true }
  ```
  This confirms the bridge captured `useAuth().login` and the prompt fires. It **cannot
  complete headlessly** (Auth0 full-page redirect / One-Tap), so there is nothing further to
  assert from it.
- **Being signed in:** `signIn(page, 'user')` from `e2e/pages/ui/visitor.ts`, or `'admin'`
  or `'pro'`. By hand: `./local sign-in user`.

## Gotchas

- **`request_sign_in` is smoke-only.** A `{ prompted: true }` return means the prompt path
  fired — it is NOT proof of a session. Do not chain a Tier-3 write after it and expect a
  token; use `signIn`.
- **If `request_sign_in` returns an error** ("auth bridge is not mounted"), the
  `WebMcpBridge` did not mount — check `VITE_WEBMCP` is on and `App.tsx` rendered the bridge
  inside `<BrowserRouter>`.
