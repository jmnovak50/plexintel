"""Optional browser-only enrollment. No application session, tool or bearer entry point."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from html import escape
import re
import secrets
from threading import Lock
import time
from urllib.parse import parse_qsl
from uuid import uuid4

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, RedirectResponse, Response

from api.services import enrollment as service, plex_service

router = APIRouter(prefix=service.PATH, include_in_schema=False)
COOKIE = "__Host-plexintel-link"
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "strict-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self' " + service.AUTH,
}


def _nonce():
    return secrets.token_urlsafe(32)


@dataclass(frozen=True, repr=False)
class Step:
    action: str
    deadline: float
    nonce: str = field(default_factory=_nonce)
    verifier: str = ""
    subject: service.Subject | None = None
    pin_id: int | None = None
    pin_code: str = ""
    client: str = ""
    evidence: service.Evidence | None = None
    snapshot: str = ""

    def valid(self):
        return self.deadline > time.time() and (not self.subject or self.subject.expires > time.time())


class BrowserSteps:
    """Single-process, bounded, volatile state. A restart or wrong worker fails closed."""

    def __init__(self):
        self.lock = Lock()
        self.items = {}

    def issue(self, response, step):
        with self.lock:
            self.items = {k: v for k, v in self.items.items() if v.valid()}
            if not step.valid() or len(self.items) >= 256:
                raise service.Denied
            session = _nonce()
            self.items[session] = step
        response.set_cookie(
            COOKIE,
            session,
            max_age=max(1, int(step.deadline - time.time())),
            secure=True,
            httponly=True,
            samesite="lax",
            path="/",
        )
        return response

    def consume(self, session, action, nonce):
        with self.lock:
            step = self.items.get(session)
            if (
                not step
                or not step.valid()
                or action != step.action
                or not secrets.compare_digest(step.nonce, nonce)
            ):
                raise service.Denied
            return self.items.pop(session)

    def discard(self, session):
        with self.lock:
            self.items.pop(session, None)


_steps = BrowserSteps()


def _page(title, body, step=None, button="", status=200):
    form = ""
    if step:
        form = f"""<form method="post" action="{service.PATH}/{step.action}">
        <input type="hidden" name="csrf" value="{step.nonce}">
        <button>{button}</button></form>"""
    html = f"""<!doctype html><html lang="en"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{title} · PlexIntel</title><style>
    body{{margin:0;background:#10151e;color:#f5f6fa;font:17px/1.55 system-ui}}
    main{{max-width:29rem;margin:9vh auto;padding:2rem}}h1{{line-height:1.15}}
    p{{overflow-wrap:anywhere}}small,a{{color:#f5bf60}}code{{font-size:2rem;letter-spacing:.2em}}
    button{{background:#f5bf60;border:0;border-radius:.45rem;padding:.8rem 1rem;
    font:inherit;font-weight:600;cursor:pointer}}form{{margin:1.6rem 0}}</style>
    <main><small>PlexIntel</small><h1>{title}</h1>{body}{form}
    <p><small>Linking verifies your Plex account. Access is checked on each request.</small></p></main></html>"""
    response = HTMLResponse(html, status_code=status, headers=HEADERS)
    if step:
        return _steps.issue(response, step)
    if status == 200:
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="lax")
    return response


def _pin_page(step):
    return _page(
        "Verify your Plex account",
        f"""
        <p>Open <a href="https://www.plex.tv/link/" target="_blank" rel="noopener noreferrer">Plex Link</a>
        in a new tab. Sign in to your own Plex account and enter this code.</p>
        <p><code>{escape(step.pin_code)}</code></p>
        <p>Keep the code private. Return here after Plex confirms it. You’ll review the account before linking.</p>
        """,
        step,
        "Check Plex verification",
    )


def _advance(cfg, step, code):
    if step.action == "start":
        callback = Step("callback", time.time() + 240, verifier=_nonce())
        url = service.authorize_url(cfg, callback.nonce, callback.verifier)
        return _steps.issue(RedirectResponse(url, status_code=303, headers=HEADERS), callback)

    if step.action == "callback":
        subject = service.exchange(cfg, code, step.verifier)
        if not step.valid():
            raise service.Denied
        state = service.submit(cfg, subject, "status")
        if state == "linked":
            return _page(
                "Already linked",
                "<p>Your Plex account is linked. No further verification is needed.</p>",
            )
        if state != "available":
            raise service.Denied
        deadline = min(subject.expires, int(time.time()) + 240)
        subject = replace(subject, expires=deadline)
        return _page(
            "Connect your Plex account",
            f"<p>You signed in as <b>{escape(subject.display)}</b>. Continue only if this is you.</p>"
            "<p>You have four minutes or until your sign-in expires to verify your account.</p>",
            Step("plex", deadline, subject=subject),
            "Get a Plex code",
        )

    subject = step.subject
    if not subject or subject.client != cfg.client_id:
        raise service.Denied
    if step.action == "plex":
        client = str(uuid4())
        pin = plex_service.enrollment_pin(client)
        if not pin["id"] or pin["token"] or not re.fullmatch(r"[A-Za-z0-9]{4,12}", pin["code"]):
            raise service.Denied
        return _pin_page(
            Step(
                "check",
                step.deadline,
                subject=subject,
                client=client,
                pin_id=pin["id"],
                pin_code=pin["code"],
            )
        )

    if step.action == "check":
        pin = plex_service.enrollment_pin(step.client, step.pin_id)
        if pin["id"] != step.pin_id or pin["code"] != step.pin_code:
            raise service.Denied
        if not pin["token"]:
            return _pin_page(replace(step, nonce=_nonce()))
        profile = plex_service.get_plex_user_info(pin.pop("token"), enrollment_client=step.client)
        if not profile or not profile.get("plex_account_id") or not profile.get("username"):
            raise service.Denied
        evidence = service.resolve(cfg, profile["plex_account_id"])
        snapshot = service.submit(cfg, subject, "preview", evidence)
        if not re.fullmatch("[a-f0-9]{64}", snapshot):
            raise service.Denied
        return _page(
            "Link these accounts?",
            f"<p>PlexIntel sign-in<br><b>{escape(subject.display)}</b></p>"
            f"<p>Plex account<br><b>{escape(profile['username'])}</b> (ID {evidence.plex})</p>"
            "<p>Only link your own account. Close this tab to cancel. Changing a link requires review.</p>",
            Step("confirm", step.deadline, subject=subject, evidence=evidence, snapshot=snapshot),
            "Confirm and link my account",
        )

    if step.action != "confirm" or not step.evidence:
        raise service.Denied
    current = service.resolve(cfg, step.evidence.plex)
    if current != step.evidence or not step.valid():
        raise service.Denied
    if service.submit(cfg, subject, "confirm", current, step.snapshot) != "created":
        raise service.Denied
    return _page("Accounts linked", "<p>Return to your chat and retry your watch statistics request.</p>")


def _config(request):
    if (
        request.url.scheme != "https"
        or request.url.netloc != service.ORIGIN.split("//")[1]
        or request.url.query
        or "authorization" in request.headers
    ):
        raise service.Denied
    return service.Config.load()


@router.get("")
def entry(request: Request):
    try:
        _config(request)
        if (
            request.headers.get("origin", service.ORIGIN) != service.ORIGIN
            or request.headers.get("sec-fetch-mode", "navigate") != "navigate"
        ):
            raise service.Denied
        _steps.discard(request.cookies.get(COOKIE))
        return _page(
            "Link your Plex account",
            "<p>Verify once so PlexIntel can identify your own Plex account. "
            "Sign in first, then verify with Plex. No watch history is requested.</p>",
            Step("start", time.time() + 240),
            "Sign in with Authentik",
        )
    except Exception:
        return Response(status_code=404, headers=HEADERS)


@router.post("/{action}")
async def advance(action: str, request: Request):
    try:
        cfg = _config(request)
    except Exception:
        return Response(status_code=404, headers=HEADERS)
    try:
        callback = action == "callback"
        origin = service.AUTH if callback else service.ORIGIN
        if (
            request.headers.getlist("origin") != [origin]
            or request.headers.get("content-type", "").split(";")[0]
            != "application/x-www-form-urlencoded"
            or not 0 < int(request.headers.get("content-length", 0)) <= 4096
        ):
            raise service.Denied
        raw = await request.body()
        if len(raw) > 4096:
            raise service.Denied
        pairs = parse_qsl(
            raw.decode("ascii"), strict_parsing=True, keep_blank_values=True, max_num_fields=2
        )
        fields = dict(pairs)
        if len(fields) != len(pairs) or set(fields) != ({"state", "code"} if callback else {"csrf"}):
            raise service.Denied
        if callback and not re.fullmatch(r"[!-~]{1,2048}", fields["code"]):
            raise service.Denied
        step = _steps.consume(
            request.cookies.get(COOKIE), action, fields["state" if callback else "csrf"]
        )
        return await run_in_threadpool(_advance, cfg, step, fields.get("code"))
    except Exception:
        # No exception details, credentials or ownership conflicts in the response.
        return _page(
            "We couldn’t verify this link",
            f'<p><a href="{service.PATH}">Start again</a> if your session expired. '
            "If this continues, ask an administrator to review your accounts.</p>",
            status=403,
        )
