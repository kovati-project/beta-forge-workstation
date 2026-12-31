// Error bodies (#289): the API answers every error with
//   {"detail": {"message": "...", "errors": [...]?}}
// Older servers sent {"detail": "text"} or FastAPI's raw validation array; both are
// still read here while a browser may talk to either version.
//
// Readable text for a FastAPI `detail`: a string as is; a validation error array of
// {loc, msg} as "field: message" joined with "; "; an object by its `message`, else
// by its `errors`, else as JSON. null when there is no detail.
export function formatDetail(d) {
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) {
    return d.map((item) => {
      if (typeof item === 'string') return item;
      if (item && typeof item === 'object' && item.msg) {
        const where = Array.isArray(item.loc)
          ? item.loc.filter((p) => p !== 'body' && p !== 'query').join('.')
          : '';
        return where ? `${where}: ${item.msg}` : item.msg;
      }
      return JSON.stringify(item);
    }).join('; ');
  }
  if (d && typeof d === 'object') {
    if (d.message) return d.message;
    if (Array.isArray(d.errors) && d.errors.length) return formatDetail(d.errors);
    return JSON.stringify(d);
  }
  return null;
}

// Turn a failed fetch Response into the message the API gave (`detail.message`,
// or an older server's string / validation array).
export async function errorDetail(response, fallback) {
  try {
    const body = await response.json();
    const text = formatDetail(body.detail);
    if (text) return text;
  } catch {
    // body was not JSON
  }
  return fallback;
}

// Routes that report on another service (Prometheus, Langfuse, Docker, Authentik)
// answer 503 with the error body when it cannot be read; until #289 they answered
// 200 {available: false, reason}. For a 503 this resolves to that older shape,
// {...empty, available: false, reason: <message>}, so a panel keeps one way of
// saying "unavailable" with either server. null for any other status.
export async function unavailableFrom(response, empty = {}) {
  if (response.status !== 503) return null;
  const reason = await errorDetail(response, `HTTP ${response.status}`);
  return { ...empty, available: false, reason };
}

// errorDetail() as an Error that also carries the response's `status`, and the
// body's `code` when it has one. `detail.outcome_unknown` (the change may have
// been made all the same) marks it `unanswered` (noAnswer).
export async function apiError(response, fallback) {
  let detail;
  try {
    detail = (await response.json()).detail;
  } catch {
    // body was not JSON
  }
  const text = formatDetail(detail);
  const error = new Error(text || fallback);
  error.status = response.status;
  if (detail?.code) error.code = detail.code;
  if (detail?.outcome_unknown === true) error.unanswered = true;
  // No reason from the API: for a gateway's 502/504 that means no answer (noAnswer).
  if (!text) error.noDetail = true;
  return error;
}

// A message about one service, naming it unless the text already does.
export const namingService = (name, message) => (message.includes(name) ? message : `${name}: ${message}`);

// fetch() rejects with a TypeError when no answer came (no connection, one cut
// off), and so does the read of a body cut off. The page's own code throws
// TypeErrors too, for a bug ("x is undefined"), and that is not a lost connection:
// only a TypeError from fetch itself or from its body read is marked, by the
// wrapper utils/http.js puts around window.fetch (withFailureMark).
export function markFetchFailure(error) {
  if (error instanceof TypeError) error.fetchFailed = true;
  return error;
}

// The ways to read a Response's body whole. An answer can be cut off after its
// status line and headers: a 200, and then the connection drops in the body. The
// read then rejects with a TypeError ("terminated", "network error"), and the
// server may well have done what it was asked: that is no answer too.
const BODY_READS = ['json', 'text', 'arrayBuffer', 'blob', 'formData'];

// `response` with the rejections of its body reads marked (markFetchFailure). A
// body that was already read is the page's own mistake: its TypeError is not marked.
export function markBodyReads(response) {
  if (!response || typeof response !== 'object') return response;
  for (const name of BODY_READS) {
    const read = response[name];
    if (typeof read !== 'function') continue;
    Object.defineProperty(response, name, {
      configurable: true,
      writable: true,
      value: function markedRead() {
        const used = response.bodyUsed;
        return read.call(response).catch((error) => { throw used ? error : markFetchFailure(error); });
      },
    });
  }
  return response;
}

// `originalFetch` with its rejections marked (markFetchFailure), and those of the
// reads of the body it answers with (markBodyReads). utils/http.js puts it around
// window.fetch, before anything else is laid over it.
export function withFailureMark(originalFetch) {
  return function markedFetch(input, init) {
    return originalFetch(input, init).then(markBodyReads, (error) => { throw markFetchFailure(error); });
  };
}

// Whether it is not known how an action's request went, so that the server may
// have done it, or may still do it: fetch() or the read of its body rejected
// (markFetchFailure), the request was aborted or timed out, a save or a long
// action was given up on (`unanswered`: utils/saveLimit.js,
// utils/serviceActions.js, utils/progress.js), the API says that it does not
// know (`unanswered` too: apiError), or a gateway's 502/504 came without the
// API's error body (Caddy's own, as readFailure() takes it). Any other HTTP
// error with the API's reason is an answer, and so is any other error: one
// thrown by the page's own code says nothing about the server.
export function noAnswer(error) {
  if (!error || typeof error !== 'object') return false;
  if (error.unanswered || (error.fetchFailed && error instanceof TypeError)) return true;
  if (error.name === 'AbortError' || error.name === 'TimeoutError') return true;
  return Boolean(error.noDetail) && (error.status === 502 || error.status === 504);
}

// What came instead of an answer. The browser's own words ("Failed to fetch")
// are kept in brackets: they say little.
function noAnswerWords(error) {
  const said = String(error.message ?? '').trim().replace(/[.\s]+$/, '');
  return said ? `no answer came (${said})` : 'no answer came';
}

// The notice for an action whose request failed; `doing` is "deleting user ana".
// With no answer (noAnswer) it does not say the action failed: it may have been
// done. Otherwise `failed` ("Error deleting user ana" by default) and the
// server's reason.
// A request given up on (`unanswered`) says that itself, in its message.
export const errorNotice = (doing, error, failed = `Error ${doing}`) => {
  if (!noAnswer(error)) return `${failed}: ${error.message}`;
  if (error.unanswered) return `Not confirmed, ${doing}: ${error.message}`;
  return `Not confirmed, ${doing}: ${asSentence(noAnswerWords(error))} It may or may not have been done.`;
};

// The dialog kind for errorNotice()'s text: a warning when it is not known how
// the action went.
export const noticeKind = (error) => (noAnswer(error) ? 'warning' : 'error');

// The 409 of an action that is refused because one is already running: the claim
// of a service (loadout-manager/api/service_locks.py), the stack lock
// (api/stack.py), or a profile switch, stop or secret rotation (main.py,
// api/secrets.py). The page can have lost track of its own request (a reload).
// An older server sends no `code`, so the text of the first two is matched too.
// An update that lost the race for a lock says so as a line of its stream.
export const isBusyRefusal = (error) => error.code === 'busy'
  || /\bis busy: .+ is in progress|^(ERROR: )?[Aa] stack update or rollback is already running|^ERROR: a profile switch is in progress;|^ERROR: A secret rotation is in progress;/.test(error.message);

// The 403 of a route that needs the admin role (loadout-manager/api/access.py
// check_admin), by its text: a settled read (utils/settle.js) has nothing else.
export const isAdminOnly = (reason) => /^Admin only:/.test(reason ?? '');

// `text` with a period if it has no closing punctuation, so that another sentence
// can follow it. Server messages often come without one. Closing quotes and
// brackets may follow the punctuation; a trailing colon or semicolon, which led to
// something that is not there, gives way to the period.
export const asSentence = (text) => {
  const body = text.trim().replace(/[\s:;]+$/, '');
  return /[.!?…]["'”’»)\]}]*$/.test(body) ? body : `${body}.`;
};

// The text every screen shows, in amber, for a busy refusal; null for any other
// error. `name` is the service the action was for, if there is one.
export function busyText(error, name = '') {
  if (!isBusyRefusal(error)) return null;
  return `Busy: ${namingService(name, error.message.replace(/^ERROR: /, ''))}`;
}

// ── A background read that failed: no answer, signed out, or the server's reason ──
//
// Behind Caddy's forward_auth (configs/caddy/Caddyfile.security), a request whose
// Authentik sign-in has expired is answered with Authentik's 302 to its authorize
// endpoint on auth.ai.local. fetch() would follow it to that other origin, which
// sends no CORS headers, and reject with the same TypeError as a network error. A
// read sent with NO_FOLLOW gets the redirect back instead, as an 'opaqueredirect'
// response. Reloading the page then leads to the sign-in: SIGNED_OUT.
//
// The API's own 401 (no identity, api/access.py unauthorized()) is different: no
// forward_auth stood in front of the request. That is the UI opened directly on the
// manager's port (http://<host>:8800) with LOADOUT_REQUIRE_AUTH on, where there is no
// sign-in to reload into: a browser can only use the UI through
// https://ai.local/loadout/ (docs/security-api-access.md). It is shown as
// NOT_SIGNED_IN with the API's reason, which says how to sign in. A 401 without the
// API's error body (not the API's) is taken as the sign-in's.
//
// A 403 is a signed-in user without the role (Admin only): the server's reason says so.
export const SIGNED_OUT = 'You may be signed out. Reload the page to sign in.';
export const NOT_SIGNED_IN = 'The API refused the request as not signed in';
// A 200 whose body could not be read as JSON, and was not the sign-in page.
export const NOT_JSON = "The API answered with something that isn't JSON";
export const NO_FOLLOW = { redirect: 'manual' };

const isJson = (response) => /\bjson\b/i.test(response.headers?.get?.('content-type') || '');

// Whether `response` is not the API's answer because a sign-in is wanted: the
// redirect not followed, a 401, or a redirect that was followed to a page that is
// not JSON.
export function isSignedOut(response) {
  if (response.type === 'opaqueredirect' || response.status === 401) return true;
  return Boolean(response.redirected) && !isJson(response);
}

// What a failed read means. `failure` is the Response that was not the answer
// (not ok, or isSignedOut), or what fetch or the body read threw. Resolves to
// {kind, reason, status}: `reason` is the server's message (detail.message) or null.
// - 'unanswered': no answer. That is also a gateway's 502/504 without the API's
//   error body: Caddy's own, when it got no answer from the API.
// - 'signed-out': the sign-in's redirect, or a 401 that is not the API's.
// - 'not-signed-in': the API's own 401 (no sign-in in front of it), with its reason.
// - 'unreadable': the answer's body was not JSON (response.json() threw a
//   SyntaxError). A followed redirect to the sign-in page never gets here: the
//   caller sees isSignedOut before it reads the body.
// - 'answered': any other answer.
export async function readFailure(failure) {
  if (failure?.name === 'SyntaxError') return { kind: 'unreadable', reason: null, status: null };
  if (typeof failure?.ok !== 'boolean') return { kind: 'unanswered', reason: null, status: null };
  const { status } = failure;
  if (failure.type === 'opaqueredirect') return { kind: 'signed-out', reason: null, status };
  const reason = await errorDetail(failure, null);
  if (status === 401 && reason) return { kind: 'not-signed-in', reason, status };
  if (isSignedOut(failure)) return { kind: 'signed-out', reason, status };
  if (!reason && (status === 502 || status === 504)) return { kind: 'unanswered', reason, status };
  return { kind: 'answered', reason, status };
}

// The line to show for readFailure()'s result: `unreachable` (the caller's words)
// for no answer, SIGNED_OUT, NOT_SIGNED_IN with the API's reason, NOT_JSON, or
// `answered` followed by the server's reason, or by "HTTP <status>" when there is none.
export function failureLine({ kind, reason, status }, unreachable, answered = '') {
  if (kind === 'unanswered') return unreachable;
  if (kind === 'signed-out') return SIGNED_OUT;
  if (kind === 'not-signed-in') return `${NOT_SIGNED_IN}: ${reason}`;
  if (kind === 'unreadable') return NOT_JSON;
  return `${answered}${reason || `HTTP ${status}`}`;
}

export const failureText = async (failure, unreachable, answered = '') => (
  failureLine(await readFailure(failure), unreachable, answered)
);

// Whether a line from failureLine asks the user to sign in: trying the read
// again does not help until they do.
export const needsSignIn = (text) => text === SIGNED_OUT || String(text ?? '').startsWith(`${NOT_SIGNED_IN}:`);

// A poll's failure as one line: it is tried again, except that signing in is up
// to the user.
export const retryNote = (text) => (needsSignIn(text) ? `⚠ ${text}` : `⚠ ${text} — retrying…`);
