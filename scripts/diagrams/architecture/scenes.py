# ruff: noqa: E501 - page text: each sentence stays on one line so a change shows as one line in a diff
"""Scenes of the architecture page: nodes, edges and the steps of each scenario, drawn from what is built.

Each node and edge belongs to one scene (its id starts with the scene prefix). The build hides everything else at
the start of a scene, so every scene can place its own nodes in the shared zones of layout.py.
Every claim in a caption must be traceable to templates/, src/, scripts/ or .github/workflows/; README.md lists the
sources and what was left out.
"""

from typing import Any

from architecture.layout import OTH, OUT, U1, U2, G

NODES: dict[str, dict[str, Any]] = {}
EDGES: dict[str, dict[str, Any]] = {}
SCENES: list[dict[str, Any]] = []
_scene = ""


def begin(scene_id: str) -> None:
    global _scene
    _scene = scene_id


def node(
    nid: str,
    slot: dict[str, int],
    kind: str,
    icon: str,
    title: str,
    sub: str,
    detail: str,
    **kw: Any,
) -> None:
    if nid in NODES:
        raise ValueError(f"duplicate node {nid}")
    NODES[nid] = {
        **slot,
        "kind": kind,
        "icon": icon,
        "title": title,
        "sub": sub,
        "detail": detail,
        "scene": _scene,
        **kw,
    }


def edge(eid: str, a: str, b: str, kind: str, label: str = "", **kw: Any) -> None:
    if eid in EDGES:
        raise ValueError(f"duplicate edge {eid}")
    e: dict[str, Any] = {"from": a, "to": b, "kind": kind, "scene": _scene, **kw}
    if label:
        e["label"] = label
    EDGES[eid] = e


def scene(
    tab: str,
    desc: str,
    steps: list[dict[str, Any]],
    late: tuple[str, ...] = (),
    start: dict[str, Any] | None = None,
) -> None:
    SCENES.append(
        {
            "id": _scene,
            "tab": tab,
            "desc": desc,
            "steps": steps,
            "late": list(late),
            "startDelta": start or {},
        }
    )


def step(title: str, text: str, **kw: Any) -> dict[str, Any]:
    return {"title": title, "text": text, **kw}


# Shared wording of nodes that appear in several scenes (each scene still has its own node id).
BROWSER = "The Flutter web page running in the browser of a signed-in or anonymous user. It keeps the ID and access tokens in memory only, never in storage or cookies."
CF = "CloudFront distribution cfd-useast2-oecalc-web-<env> (frontend stack): HTTP/2 and HTTP/3, IPv6, TLS 1.2 minimum with the us-east-1 certificate. Default behavior to the web bucket; ordered behavior /auth/* to the BFF function URL. Price class 100 in dev, All in prod."
BFF = "Lambda function fnc-useast2-oecalc-auth-bff-<env> (auth-bff stack, SAM): Python 3.14, arm64, 256 MB, 10 s, outside any VPC. Its function URL takes only AWS_IAM-signed calls and its resource policy admits only this distribution. Routes: POST /auth/login, /auth/refresh, /auth/logout."
COG = "Cognito user pool cgnp-useast2-oecalc-<env> (auth stack), tier LITE, email as username, users created by the owner only. Confidential app client cgnc-useast2-oecalc-<env> (secret, used by the BFF) and public client cgnc-useast2-oecalc-wscli-<env> (no secret, command-line tools and e2e tests). Tokens: ID and access 1 hour, refresh 24 hours, revocation on."
SEC = "Secret sm-useast2-oecalc-auth-app-client-<env> (auth stack): the confidential app client secret, filled from the client at deploy time. AWS managed key, no rotation, resource policy denies non-TLS access. Only the BFF role may read it."
WAF = "An existing WAFv2 web ACL (CloudFront scope) created outside this repository and passed by ARN in the GitHub variable WAF_WEB_ACL_ARN. prod only: dev has none, and the prod templates refuse an empty ARN."
OWNER = "The owner of the project. Receives the alert e-mails (address in the GitHub secret SUPPORT_EMAIL, never in the repository) and creates the users of the pool."

# =====================================================================================================
# 1. Page load
# =====================================================================================================
begin("load")
node("l_browser", OUT(300), "client", "client-light", "Browser", "opens the page", BROWSER)
node(
    "l_waf",
    OTH(440),
    "edge",
    "waf",
    "Shared WAF",
    "web ACL, by ARN",
    WAF,
    badge="PROD ONLY",
    bk="info",
)
node(
    "l_r53",
    G(120),
    "edge",
    "route-53",
    "Route 53 records",
    "A and AAAA alias",
    "Records WebRecordA and WebRecordAAAA (frontend stack): alias of the environment domain to the distribution, IPv4 and IPv6. They are written into a hosted zone that already exists in the account (GitHub variable ROUTE53_ZONE_ID); the zone itself is not created here.",
)
node("l_cf", G(300), "edge", "cloudfront", "CloudFront", "distribution", CF)
node(
    "l_s3",
    U2(0, 300),
    "data",
    "s3-bucket",
    "Web bucket",
    "private, versioned",
    "bckt-useast2-oecalc-web-<env>-<account-id> (frontend stack): the compiled Flutter page. Public access blocked, owner-enforced objects, AES256, versioning with old versions expiring after 30 days. Its policy lets only this distribution read (s3:GetObject) and denies non-TLS access.",
)
node(
    "l_acm",
    U1(0),
    "auth",
    "certificate-manager",
    "ACM certificate",
    "RSA 2048, DNS",
    "Certificate of the environment domain (cert stack, us-east-1, because CloudFront only accepts certificates from there). Validated by DNS in the existing zone; renews by itself while the validation record stays.",
)
edge("l_br_r53", "l_browser", "l_r53", "call", "DNS", fromSide="t", toSide="l", labelAt=0.8)
edge(
    "l_br_cf",
    "l_browser",
    "l_cf",
    "call",
    "HTTPS",
    fromSide="r",
    toSide="l",
    fromAt=0.6,
    toAt=0.6,
    labelAt=0.25,
)
edge(
    "l_waf_cf", "l_waf", "l_cf", "event", "web ACL", fromSide="r", toSide="b", toAt=0.3, labelAt=0.3
)
edge(
    "l_acm_cf",
    "l_acm",
    "l_cf",
    "event",
    "TLS certificate",
    fromSide="t",
    toSide="b",
    fromAt=0.9,
    toAt=0.9,
    labelAt=0.25,
)
edge("l_cf_s3", "l_cf", "l_s3", "call", "OAC", fromSide="r", toSide="l")
scene(
    "1. Page load",
    "How the page reaches the browser: DNS, CloudFront and the private bucket. Everything here is built by this repository except the shared web ACL.",
    [
        step(
            "The browser looks up the name",
            "The A and AAAA alias records of the environment domain point at the distribution. This repository adds the two records; the hosted zone already exists in the account.",
            flow=["l_br_r53", "~l_br_r53"],
        ),
        step(
            "HTTPS to CloudFront",
            "The certificate from us-east-1 serves TLS 1.2 or later, SNI only. For the page, plain HTTP is redirected to HTTPS.",
            flow=["l_br_cf"],
            edges={"l_acm_cf": "on"},
            pulse=["l_acm"],
        ),
        step(
            "prod only: the shared web ACL",
            "In prod the distribution is associated with an existing WAF web ACL, passed by ARN. dev has no web ACL; the prod stack refuses an empty ARN.",
            flow=["l_waf_cf"],
            pulse=["l_waf"],
        ),
        step(
            "CloudFront reads the private bucket",
            "The default behavior goes to the origin s3-web. Origin access control signs each read (SigV4) and the bucket policy admits only this distribution, over TLS.",
            flow=["l_cf_s3"],
        ),
        step(
            "Cached, compressed, with headers",
            "The managed CachingOptimized policy caches the files and compresses them. The response headers policy adds HSTS (two years, preload), nosniff, frame DENY, a referrer policy and the Content Security Policy.",
            flow=["~l_cf_s3", "~l_br_cf"],
        ),
        step(
            "Deep links fall back to the app",
            "A path that is not a file makes the bucket answer 403 or 404. CloudFront turns both into /index.html with 200 (cached 60 seconds), so the Flutter router shows the right screen.",
            flow=["l_br_cf", "l_cf_s3", "~l_cf_s3", "~l_br_cf"],
        ),
        step(
            "The page starts",
            "The page loads every asset from its own origin (built with --no-web-resources-cdn) and at once asks the BFF whether a session exists: next scene.",
            pulse=["l_browser"],
        ),
    ],
)

# =====================================================================================================
# 2. Sign-in
# =====================================================================================================
begin("signin")
node("s_browser", OUT(300), "client", "client-light", "Browser", "login form", BROWSER)
node(
    "s_cf",
    G(300),
    "edge",
    "cloudfront",
    "CloudFront",
    "/auth/* behavior",
    CF
    + " The /auth/* behavior uses the managed CachingDisabled policy and forwards all viewer headers except Host.",
)
node("s_bff", U2(0, 300), "compute", "lambda-function", "BFF function", "function URL, IAM", BFF)
node("s_sec", U2(1, 120), "data", "secrets-manager", "Secrets Manager", "app client secret", SEC)
node("s_cog", U2(2, 300), "auth", "cognito", "Cognito pool", "confidential client", COG)
node(
    "s_logs",
    U2(0, 480),
    "ops",
    "cw-logs",
    "BFF log group",
    "one JSON line",
    "/aws/lambda/fnc-useast2-oecalc-auth-bff-<env> (auth-bff stack), 30 days in dev and 365 in prod. One JSON line per request: endpoint, status, outcome and request ID. Never the password, a token, the cookie or the username (a failed login logs only a 12-character hash of it).",
)
edge("s_br_cf", "s_browser", "s_cf", "call", "POST /auth/*", fromSide="r", toSide="l", labelAt=0.3)
edge("s_cf_bff", "s_cf", "s_bff", "call", "", fromSide="r", toSide="l")
edge(
    "s_bff_sec", "s_bff", "s_sec", "call", "GetSecretValue", fromSide="t", toSide="l", labelAt=0.75
)
edge("s_bff_cog", "s_bff", "s_cog", "call", "InitiateAuth", fromSide="r", toSide="l", labelAt=0.5)
edge("s_bff_logs", "s_bff", "s_logs", "data", "log line", fromSide="b", toSide="t", labelAt=0.5)
scene(
    "2. Sign-in",
    "Login through the BFF, which runs behind the same CloudFront distribution. The page never talks to Cognito itself and never sees the refresh token.",
    [
        step(
            "Is there a session already?",
            "At start the page posts /auth/refresh. Without the cookie the BFF answers 401 and the page shows the login form.",
            flow=["s_br_cf", "s_cf_bff", "~s_cf_bff", "~s_br_cf"],
        ),
        step(
            "The user signs in",
            "Email and password go as JSON in POST /auth/login to the page's own origin, with X-Requested-With and the SHA-256 of the body, which CloudFront needs to sign a POST.",
            flow=["s_br_cf"],
        ),
        step(
            "/auth/* goes to the BFF, signed",
            "No caching on this path. Origin access control signs the request; the function URL accepts only signed calls and its permissions admit only this distribution.",
            flow=["s_cf_bff"],
        ),
        step(
            "Cold start reads the client secret",
            "Once per cold start the function reads the confidential client secret with its own role and keeps it in memory. A missing secret makes the start fail, so the cause is obvious.",
            flow=["s_bff_sec", "~s_bff_sec"],
        ),
        step(
            "The BFF checks the request",
            "POST only; Origin, when sent, must be the page origin; X-Requested-With and JSON are required; body up to 4 KB, fields up to 256 characters. Anything else is a 400.",
            pulse=["s_bff"],
        ),
        step(
            "Cognito checks the password",
            "InitiateAuth with USER_PASSWORD_AUTH and a SECRET_HASH made with the client secret. The call is unsigned (no AWS credentials) but authenticated as the confidential client.",
            flow=["s_bff_cog", "~s_bff_cog"],
        ),
        step(
            "Tokens back, refresh token in a cookie",
            "200 with the ID and access tokens (1 hour). The refresh token goes only into the cookie __Secure-oecalc-refresh: HttpOnly, Secure, SameSite=Strict, Path=/auth, 24 hours from this login.",
            flow=["~s_cf_bff", "~s_br_cf"],
        ),
        step(
            "One log line per request",
            "The BFF writes one JSON line with the endpoint, status and outcome. The page keeps the tokens in memory and shows the calculator.",
            flow=["s_bff_logs"],
            pulse=["s_browser"],
        ),
    ],
)

# =====================================================================================================
# 3. Calculator backends (other repositories)
# =====================================================================================================
begin("api")
node("a_browser", OUT(300), "client", "client-light", "Browser", "with ID token", BROWSER)
node(
    "a_r53",
    OTH(40),
    "edge",
    "route-53",
    "API hostname",
    "weighted records",
    "api.<page host>: hostname, certificate and weighted Route 53 records owned by the shared-resources repository. The weights decide which backend answers; changing them never rebuilds the page.",
)
node(
    "a_rest",
    OTH(130),
    "compute",
    "generic-application-light",
    "REST backends",
    "sls, ecs, eks",
    "The calculator backends of other repositories (the page code names sls, ecs and eks). They share one contract: POST /api/v1/<operation> and GET /api/v1/history, and they validate the ID token against this pool. No official icon for an unknown backend: generic application icon.",
)
node(
    "a_ws",
    OTH(220),
    "compute",
    "api-gateway",
    "WebSocket API",
    "real-time mode",
    "Real-time calculation backend in another repository (API Gateway WebSocket, per the page code). Address from the build variable WS_BASE_URL, set for dev only.",
    badge="DEV ONLY",
    bk="info",
)
node(
    "a_appsync",
    OTH(420),
    "data",
    "appsync",
    "AppSync",
    "live history",
    "AppSync Events (real-time and HTTP domains) and a GraphQL history API in another repository, not documented here. Addresses from EVENTS_REALTIME_DOMAIN, EVENTS_HTTP_DOMAIN and GRAPHQL_URL, set for dev only.",
    badge="DEV ONLY",
    bk="info",
)
node(
    "a_ai",
    OTH(510),
    "compute",
    "api-gateway",
    "AI API",
    "natural language",
    "AI calculation API of another repository (API Gateway, per the page code), not documented here. Address from the build variable AI_API_BASE_URL; without it the AI tab is disabled and no request is sent.",
)
node("a_cf", G(300), "edge", "cloudfront", "CloudFront", "/auth/refresh", CF)
node("a_bff", U2(0, 300), "compute", "lambda-function", "BFF function", "token renewal", BFF)
node("a_cog", U2(2, 130), "auth", "cognito", "Cognito pool", "token issuer", COG)
edge(
    "a_br_r53",
    "a_browser",
    "a_r53",
    "call",
    "DNS",
    fromSide="t",
    toSide="l",
    fromAt=0.85,
    labelAt=0.85,
)
edge(
    "a_br_rest",
    "a_browser",
    "a_rest",
    "call",
    "Bearer",
    fromSide="t",
    toSide="l",
    fromAt=0.6,
    labelAt=0.85,
)
edge(
    "a_br_ws",
    "a_browser",
    "a_ws",
    "call",
    "wss",
    fromSide="t",
    toSide="l",
    fromAt=0.35,
    labelAt=0.8,
)
edge(
    "a_br_appsync",
    "a_browser",
    "a_appsync",
    "call",
    "token",
    fromSide="b",
    toSide="l",
    fromAt=0.4,
    labelAt=0.8,
)
edge(
    "a_br_ai",
    "a_browser",
    "a_ai",
    "call",
    "Bearer",
    fromSide="b",
    toSide="l",
    fromAt=0.15,
    labelAt=0.85,
)
edge(
    "a_rest_cog",
    "a_rest",
    "a_cog",
    "event",
    "trusts this pool",
    fromSide="r",
    toSide="l",
    labelAt=0.5,
)
edge("a_br_cf", "a_browser", "a_cf", "call", "refresh", fromSide="r", toSide="l", labelAt=0.5)
edge("a_cf_bff", "a_cf", "a_bff", "call", "", fromSide="r", toSide="l")
scene(
    "3. Calculator backends",
    "The page calls backends of other repositories directly with the ID token; the BFF only renews it. Grey dashed zone: not built here.",
    [
        step(
            "The page works out the API address",
            "https://api.<page host>/api/v1, from the host of the page, unless the build sets API_BASE_URL. localhost or an IP address gives no address; the label is read-only.",
            pulse=["a_browser"],
        ),
        step(
            "DNS picks a backend",
            "The API hostname and its weighted records belong to shared-resources; the weights decide whether sls, ecs or eks answers.",
            flow=["a_br_r53", "~a_br_r53"],
        ),
        step(
            "Calculation with the ID token",
            "POST <api>/add, sub, mul or div with Authorization: Bearer <ID token>, only to https (or localhost). The answer holds the result and the name of the backend.",
            flow=["a_br_rest", "~a_br_rest"],
        ),
        step(
            "The backend trusts this pool",
            "The backends validate the ID token against this environment's pool and app client. The owner copies both identifiers by hand from the summary of each deployment.",
            flow=["a_rest_cog"],
        ),
        step(
            "A 401 renews the token once",
            "An ID token that expires within 60 seconds is renewed first. A 401 from a backend triggers one /auth/refresh and one retry; a second 401 ends the session.",
            flow=["a_br_cf", "a_cf_bff", "~a_cf_bff", "~a_br_cf", "a_br_rest"],
        ),
        step(
            "History",
            "GET <api>/history with a page size of 10 and a cursor. The page reloads it 2 seconds after a calculation, because the backend writes history asynchronously.",
            flow=["a_br_rest", "~a_br_rest"],
        ),
        step(
            "Real-time mode (dev only)",
            "A WebSocket to WS_BASE_URL (wss only) with the ID token as the one query parameter. It pings every 5 minutes, reconnects up to 5 times and rotates the connection before 2 hours.",
            flow=["a_br_ws", "~a_br_ws"],
        ),
        step(
            "Live history (dev only)",
            "An AppSync Events WebSocket with the ID token in the authorization subprotocol, subscribed to the user's history channel, plus a GraphQL history query.",
            flow=["a_br_appsync", "~a_br_appsync"],
        ),
        step(
            "AI assistant",
            "POST <AI address>/calculate with the bearer ID token; a sentence of up to 200 characters, 30-second timeout. Without AI_API_BASE_URL the tab shows a not-available message and calls no host.",
            flow=["a_br_ai", "~a_br_ai"],
        ),
    ],
)

# =====================================================================================================
# 4. Session renewal and sign-out
# =====================================================================================================
begin("session")
node("r_browser", OUT(300), "client", "client-light", "Browser", "cookie + memory", BROWSER)
node("r_cf", G(300), "edge", "cloudfront", "CloudFront", "/auth/* behavior", CF)
node("r_bff", U2(0, 300), "compute", "lambda-function", "BFF function", "refresh, logout", BFF)
node("r_cog", U2(2, 300), "auth", "cognito", "Cognito pool", "confidential client", COG)
edge("r_br_cf", "r_browser", "r_cf", "call", "POST /auth/*", fromSide="r", toSide="l", labelAt=0.3)
edge("r_cf_bff", "r_cf", "r_bff", "call", "", fromSide="r", toSide="l")
edge("r_bff_cog", "r_bff", "r_cog", "call", "renew / revoke", fromSide="r", toSide="l")
scene(
    "4. Refresh and sign-out",
    "How the session is renewed without ever showing the refresh token to the page, and how it ends.",
    [
        step(
            "When the page renews",
            "At page start, when the ID token expires within 60 seconds, or after a 401 from a backend. Renewals that overlap share one request.",
            pulse=["r_browser"],
        ),
        step(
            "POST /auth/refresh with the cookie",
            "The browser adds the HttpOnly cookie by itself, only on /auth paths of this origin. The page code never reads it.",
            flow=["r_br_cf", "r_cf_bff"],
        ),
        step(
            "Cognito renews the tokens",
            "GetTokensFromRefreshToken with the refresh token and the client secret.",
            flow=["r_bff_cog", "~r_bff_cog"],
        ),
        step(
            "New tokens, same cookie",
            "200 with a new ID and access token, and no Set-Cookie: the session still ends 24 hours after the login, however often it is renewed.",
            flow=["~r_cf_bff", "~r_br_cf"],
        ),
        step(
            "Expired or revoked",
            "A missing, malformed, expired or revoked refresh token gives 401 and clears the cookie; the login screen says the session expired. A refresh token of the public client is refused the same way.",
            flow=["r_br_cf", "r_cf_bff", "r_bff_cog", "~r_bff_cog", "~r_cf_bff", "~r_br_cf"],
            nodes={"r_browser": {"badge": "EXPIRED", "bk": "warn"}},
        ),
        step(
            "Sign out",
            "POST /auth/logout: RevokeToken with the client secret, then 204 and the cookie cleared (Max-Age=0). The page drops the tokens from memory.",
            flow=["r_br_cf", "r_cf_bff", "r_bff_cog", "~r_bff_cog", "~r_cf_bff", "~r_br_cf"],
            nodes={"r_browser": {"badge": "SIGNED OUT", "bk": "idle"}},
        ),
        step(
            "Revocation fails",
            "502 'logged out here, but the session could not be revoked', and the cookie is cleared anyway. The page ends the session even when the BFF cannot be reached.",
            flow=["r_br_cf", "r_cf_bff", "!r_bff_cog", "~r_cf_bff", "~r_br_cf"],
        ),
    ],
)

# =====================================================================================================
# 5. Rejected requests
# =====================================================================================================
begin("reject")
node("j_browser", OUT(300), "client", "client-light", "Browser", "or any client", BROWSER)
node(
    "j_direct",
    OUT(520),
    "client",
    "client-light",
    "Direct caller",
    "skips CloudFront",
    "Any client that calls the function URL host directly instead of the page domain.",
)
node(
    "j_waf",
    OTH(440),
    "edge",
    "waf",
    "Shared WAF",
    "web ACL, by ARN",
    WAF,
    badge="PROD ONLY",
    bk="info",
)
node("j_cf", G(300), "edge", "cloudfront", "CloudFront", "single entry point", CF)
node("j_bff", U2(0, 300), "compute", "lambda-function", "BFF function", "validates input", BFF)
node("j_cog", U2(2, 300), "auth", "cognito", "Cognito pool", "confidential client", COG)
edge("j_br_cf", "j_browser", "j_cf", "call", "POST /auth/*", fromSide="r", toSide="l", labelAt=0.3)
edge(
    "j_waf_cf", "j_waf", "j_cf", "event", "web ACL", fromSide="r", toSide="b", toAt=0.3, labelAt=0.3
)
edge("j_cf_bff", "j_cf", "j_bff", "call", "", fromSide="r", toSide="l")
edge("j_bff_cog", "j_bff", "j_cog", "call", "InitiateAuth", fromSide="r", toSide="l")
edge("j_direct_bff", "j_direct", "j_bff", "call", "unsigned", fromSide="r", toSide="b", labelAt=0.3)
scene(
    "5. Rejected requests",
    "What is refused, where, and with which status. Status codes come from the BFF code; the web ACL rules are not in this repository.",
    [
        step(
            "prod: the shared web ACL first",
            "In prod the shared web ACL inspects every request to the distribution before CloudFront serves it. Its rules and its answer are defined outside this repository.",
            flow=["j_waf_cf"],
            pulse=["j_waf"],
        ),
        step(
            "Direct call to the function URL",
            "The function URL demands an AWS_IAM signature, so an unsigned call from outside CloudFront is refused with 403 (checked in dev).",
            flow=["!j_direct_bff"],
            nodes={"j_direct": {"badge": "403", "bk": "bad"}},
        ),
        step(
            "Malformed request",
            "Not a POST, a path other than login, refresh or logout, a foreign Origin, no X-Requested-With, not JSON or too large: 400 'The request is not valid.' Cognito is never called.",
            flow=["j_br_cf", "j_cf_bff", "~j_cf_bff", "~j_br_cf"],
            nodes={"j_browser": {"badge": "400", "bk": "bad"}},
        ),
        step(
            "Wrong password",
            "Unknown user, wrong password or unconfirmed user all give the same 401, so a guess cannot tell them apart. The log keeps the Cognito error type and a 12-character hash of the username.",
            flow=["j_br_cf", "j_cf_bff", "j_bff_cog", "~j_bff_cog", "~j_cf_bff", "~j_br_cf"],
            nodes={"j_browser": {"badge": "401", "bk": "bad"}},
        ),
        step(
            "Too many attempts",
            "When Cognito throttles (TooManyRequests or LimitExceeded) the BFF answers 429 and asks to wait a few minutes.",
            flow=["j_br_cf", "j_cf_bff", "j_bff_cog", "~j_bff_cog", "~j_cf_bff", "~j_br_cf"],
            nodes={"j_browser": {"badge": "429", "bk": "warn"}},
        ),
        step(
            "Password reset required",
            "The page supports no extra sign-in step: a required password reset gives 409 and asks the user to contact the administrator.",
            flow=["j_br_cf", "j_cf_bff", "j_bff_cog", "~j_bff_cog", "~j_cf_bff", "~j_br_cf"],
            nodes={"j_browser": {"badge": "409", "bk": "warn"}},
        ),
        step(
            "The BFF never answers 403 or 404",
            "CloudFront turns any 403 or 404 into the app page, also on /auth/*. So the BFF uses other codes, and the deployment smoke test expects 401 JSON from /auth/refresh.",
            pulse=["j_cf"],
            nodes={"j_browser": {"badge": ""}, "j_direct": {"badge": ""}},
        ),
    ],
)

# =====================================================================================================
# 6. Failures and alarms
# =====================================================================================================
begin("fail")
node("f_browser", OUT(300), "client", "client-light", "Browser", "sees the error", BROWSER)
node("f_owner", OUT(560), "ops", "user-light", "Owner", "alert e-mail", OWNER)
node("f_cf", G(300), "edge", "cloudfront", "CloudFront", "/auth/* behavior", CF)
node("f_bff", U2(0, 300), "compute", "lambda-function", "BFF function", "fails or throttled", BFF)
node("f_sec", U2(1, 120), "data", "secrets-manager", "Secrets Manager", "read at cold start", SEC)
node("f_cog", U2(2, 300), "auth", "cognito", "Cognito pool", "may be unreachable", COG)
node(
    "f_logs",
    U2(0, 480),
    "ops",
    "cw-logs",
    "BFF log group",
    "error records",
    "/aws/lambda/fnc-useast2-oecalc-auth-bff-<env>: one record per request, internal_error for an unexpected failure, with the request ID.",
)
node(
    "f_alarm",
    U2(1, 480),
    "ops",
    "cw-alarm",
    "BFF alarms",
    "errors, throttles",
    "alrm-useast2-oecalc-auth-bff-errors-<env> and -throttles-<env> (auth-bff stack): Lambda Errors and Throttles, sum over 5 minutes, at least 1. Missing data is not a breach; they notify on alarm and on OK.",
)
node(
    "f_topic",
    U2(2, 480),
    "ops",
    "sns-topic",
    "BFF alert topic",
    "us-east-2, e-mail",
    "sns-useast2-oecalc-auth-bff-alerts-<env> (auth-bff stack): an alarm can only notify a topic of its own Region, so the BFF has its own topic. Only CloudWatch of this account may publish, over TLS. E-mail subscription to SUPPORT_EMAIL, confirmed once by the owner.",
)
edge("f_br_cf", "f_browser", "f_cf", "call", "POST /auth/*", fromSide="r", toSide="l", labelAt=0.3)
edge("f_cf_bff", "f_cf", "f_bff", "call", "", fromSide="r", toSide="l")
edge("f_bff_cog", "f_bff", "f_cog", "call", "", fromSide="r", toSide="l")
edge("f_bff_sec", "f_bff", "f_sec", "call", "cold start", fromSide="t", toSide="l", labelAt=0.75)
edge("f_bff_logs", "f_bff", "f_logs", "data", "record", fromSide="b", toSide="t")
edge(
    "f_bff_alarm",
    "f_bff",
    "f_alarm",
    "data",
    "metrics",
    fromSide="r",
    toSide="t",
    fromAt=0.85,
    labelAt=0.4,
)
edge("f_alarm_topic", "f_alarm", "f_topic", "alert", "", fromSide="r", toSide="l")
edge(
    "f_topic_owner",
    "f_topic",
    "f_owner",
    "alert",
    "e-mail",
    fromSide="b",
    toSide="r",
    via=[[1244, 588]],
    labelAt=0.5,
)
scene(
    "6. Failures and alarms",
    "What the user sees when something breaks inside, and how the owner learns about it.",
    [
        step(
            "Cognito cannot be reached",
            "A network error or an unexpected Cognito answer gives 503 'temporarily unavailable'. On refresh the cookie is kept, so a retry can still work.",
            flow=["f_br_cf", "f_cf_bff", "!f_bff_cog", "~f_cf_bff", "~f_br_cf"],
            nodes={"f_browser": {"badge": "503", "bk": "bad"}},
        ),
        step(
            "Unexpected error in the BFF",
            "Any other exception becomes a generic 500 with the request ID and no detail, and one log record with the outcome internal_error.",
            flow=["f_br_cf", "f_cf_bff", "f_bff_logs", "~f_cf_bff", "~f_br_cf"],
            nodes={"f_browser": {"badge": "500", "bk": "bad"}},
        ),
        step(
            "Secret unreadable at cold start",
            "If the secret cannot be read, the function refuses to start, so login, refresh and logout fail until it is readable again.",
            flow=["!f_bff_sec"],
            alarm=["f_bff"],
        ),
        step(
            "Errors alarm",
            "One Lambda error in 5 minutes puts the Errors alarm in ALARM; it notifies the BFF alert topic in us-east-2.",
            flow=["f_bff_alarm", "f_alarm_topic"],
            alarm=["f_alarm"],
        ),
        step(
            "Throttles alarm",
            "The function has no reserved concurrency (ADR 0002). One throttle in 5 minutes means the account concurrency ran out (a burst or an attack) and raises the Throttles alarm.",
            flow=["f_bff_alarm", "f_alarm_topic"],
            alarm=["f_alarm"],
        ),
        step(
            "E-mail to the owner",
            "The topic e-mails the owner on ALARM and again on OK. The subscription must be confirmed once; until then nothing is delivered.",
            flow=["f_topic_owner"],
            pulse=["f_owner"],
        ),
    ],
)

# =====================================================================================================
# 7. Certificate and users (operations)
# =====================================================================================================
begin("ops")
node("o_owner", OUT(560), "ops", "user-light", "Owner", "users, alerts", OWNER)
node(
    "o_cli",
    OTH(160),
    "client",
    "generic-application-light",
    "Websocket CLI",
    "and e2e tests",
    "Command-line tool and end-to-end tests of the websocket repository. They sign in at Cognito directly with the public client (no secret), without CloudFront, the BFF or the web ACL. No official icon for a command-line tool: generic application icon.",
)
node(
    "o_r53",
    G(300),
    "edge",
    "route-53",
    "Route 53 zone",
    "validation record",
    "The existing hosted zone of the account (GitHub variable ROUTE53_ZONE_ID). CloudFormation writes the certificate validation CNAME into it; the zone is not created by this repository.",
)
node(
    "o_acm",
    U1(0),
    "auth",
    "certificate-manager",
    "ACM certificate",
    "us-east-1, DNS",
    "Certificate of the environment domain (cert stack). CloudFront accepts only us-east-1 certificates, and ACM publishes DaysToExpiry only there.",
)
node(
    "o_alarm",
    U1(1),
    "ops",
    "cw-alarm",
    "Expiry alarms",
    "30 and 7 days",
    "alrm-useast1-oecalc-web-cert-expiry-30d-<env> and -7d-<env> (cert stack): DaysToExpiry, minimum per day, at or below 30 and 7 days. Missing data is not a breach.",
)
node(
    "o_topic",
    U1(2),
    "ops",
    "sns-topic",
    "Web alert topic",
    "us-east-1, e-mail",
    "sns-useast1-oecalc-web-alerts-<env> (cert stack): only CloudWatch of this account may publish, over TLS. E-mail subscription to SUPPORT_EMAIL.",
)
node("o_cog", U2(2, 160), "auth", "cognito", "Cognito pool", "two app clients", COG)
edge(
    "o_acm_r53",
    "o_acm",
    "o_r53",
    "event",
    "DNS validation",
    fromSide="t",
    toSide="b",
    fromAt=0.9,
    toAt=0.9,
    labelAt=0.25,
)
edge("o_acm_alarm", "o_acm", "o_alarm", "data", "", fromSide="r", toSide="l")
edge("o_alarm_topic", "o_alarm", "o_topic", "alert", "", fromSide="r", toSide="l")
edge(
    "o_topic_owner",
    "o_topic",
    "o_owner",
    "alert",
    "e-mail",
    fromSide="b",
    toSide="b",
    via=[[996, 790], [100, 790]],
    labelAt=0.5,
)
edge(
    "o_owner_cog",
    "o_owner",
    "o_cog",
    "control",
    "creates users",
    fromSide="r",
    toSide="b",
    via=[[640, 588], [640, 260], [1244, 260]],
    labelAt=0.75,
)
edge("o_cli_cog", "o_cli", "o_cog", "call", "public client", fromSide="r", toSide="l", labelAt=0.5)
scene(
    "7. Certificate and users",
    "The operations the owner relies on: the certificate renews itself and warns before expiry; users exist only when the owner creates them.",
    [
        step(
            "DNS validation",
            "CloudFormation writes the validation record into the existing zone and ACM issues the RSA 2048 certificate in us-east-1.",
            flow=["o_acm_r53"],
        ),
        step(
            "Renewal is automatic",
            "A DNS-validated certificate renews by itself as long as the validation record stays. The CloudFormation deploy script refuses a certificate that is not ISSUED or not for the environment domain.",
            pulse=["o_acm"],
        ),
        step(
            "Expiry alarms",
            "Once a day the minimum DaysToExpiry is compared with 30 and 7 days; at or below, the alarm goes to ALARM and notifies the web alert topic in us-east-1.",
            flow=["o_acm_alarm", "o_alarm_topic"],
            alarm=["o_alarm"],
        ),
        step(
            "E-mail to the owner",
            "The topic e-mails the owner on ALARM and on OK.",
            flow=["o_topic_owner"],
            pulse=["o_owner"],
        ),
        step(
            "Only the owner creates users",
            "There is no self sign-up and no hosted UI. A new user gets a temporary password valid 7 days; passwords need 12 characters of every class; account recovery is admin only; MFA is off.",
            flow=["o_owner_cog"],
        ),
        step(
            "The public client",
            "The websocket command-line tool and its e2e tests sign in at Cognito directly with the public client, which has no secret. Its refresh tokens are refused by the BFF.",
            flow=["o_cli_cog", "~o_cli_cog"],
        ),
    ],
)

# =====================================================================================================
# 8. Release
# =====================================================================================================
begin("release")
node(
    "p_gh",
    OUT(300),
    "ops",
    "git-repository-light",
    "GitHub",
    "Actions, OIDC",
    "GitHub Actions of this repository: deploy-dev.yml (develop) and deploy-prod.yml (main) call deploy.yml on a manual run, or on a push only when the repository variable DEPLOY_ON_PUSH is 'true' (false today: a push runs CI only). It assumes the ROLE_ARN role of the environment through OIDC; that role is not created by this repository. No official icon for GitHub: generic Git repository icon.",
)
node(
    "p_ssm",
    OTH(80),
    "ops",
    "ssm-parameter-store",
    "SSM parameter",
    "artifacts name",
    "/<org>/account-addons/sam-artifacts/bucket-name, created by the account add-ons repository. A missing parameter stops the deployment.",
)
node(
    "p_art",
    OTH(170),
    "data",
    "s3-bucket",
    "SAM artifacts",
    "add-ons bucket",
    "Shared artifacts bucket of the account add-ons repository. sam package uploads the BFF code under the prefix of this repository and environment.",
)
node(
    "p_back",
    OTH(680),
    "compute",
    "generic-application-light",
    "Backend repos",
    "sls, ecs, ...",
    "The backend repositories. They read COGNITO_USER_POOL_ID and COGNITO_APP_CLIENT_ID from their own GitHub environment variables; the owner copies them there by hand. No official icon: generic application icon.",
)
node(
    "p_stk",
    U2(1, 300),
    "ops",
    "cfn-stack",
    "Four stacks",
    "guarded change sets",
    "auth, cert (us-east-1), auth-bff (SAM) and frontend, in that order, through scripts/cfn_deploy.py. With IAC_TOOL=terraform, Terragrunt builds the same resources instead.",
)
node(
    "p_s3",
    U2(0, 440),
    "data",
    "s3-bucket",
    "Web bucket",
    "page upload",
    "bckt-useast2-oecalc-web-<env>-<account-id>: aws s3 sync --delete of the compiled page.",
)
node("p_cf", G(560), "edge", "cloudfront", "CloudFront", "invalidation", CF)
edge(
    "p_gh_ssm",
    "p_gh",
    "p_ssm",
    "control",
    "bucket name",
    fromSide="t",
    toSide="l",
    fromAt=0.3,
    labelAt=0.8,
)
edge(
    "p_gh_art",
    "p_gh",
    "p_art",
    "control",
    "sam package",
    fromSide="t",
    toSide="l",
    fromAt=0.6,
    labelAt=0.8,
)
edge("p_gh_stk", "p_gh", "p_stk", "control", "change sets", fromSide="r", toSide="l", labelAt=0.2)
edge(
    "p_gh_back",
    "p_gh",
    "p_back",
    "event",
    "hand-off (by hand)",
    fromSide="b",
    toSide="l",
    fromAt=0.2,
    labelAt=0.85,
)
edge(
    "p_gh_s3",
    "p_gh",
    "p_s3",
    "control",
    "s3 sync",
    fromSide="b",
    toSide="l",
    fromAt=0.5,
    labelAt=0.6,
)
edge(
    "p_gh_cf",
    "p_gh",
    "p_cf",
    "control",
    "invalidate, smoke test",
    fromSide="b",
    toSide="l",
    fromAt=0.8,
    labelAt=0.7,
)
scene(
    "8. Release",
    "What a deployment of dev (develop) or prod (main) does, after CI is green. docs/workflows-flow-animation.html shows every job, step and failure.",
    [
        step(
            "Run, then CI",
            "Deploy DEV (develop) and Deploy PROD (main) run the six CI jobs first. The reusable deployment follows on a manual run, or on a push only when DEPLOY_ON_PUSH is 'true' (today a push runs CI only).",
            pulse=["p_gh"],
        ),
        step(
            "Guards before any change",
            "IAC_TOOL value, branch and environment pair, variables and secrets, the OIDC login, the account check and the owner guard. Any failure stops the job before AWS changes.",
            pulse=["p_gh"],
        ),
        step(
            "Package the BFF",
            "The deploy script reads the artifacts bucket name from SSM and runs sam build and sam package into that bucket of the add-ons repository.",
            flow=["p_gh_ssm", "p_gh_art"],
        ),
        step(
            "Four stacks, guarded change sets",
            "auth, cert, auth-bff, frontend. A change set runs only if it adds resources or changes them in place; replacing or removing anything is refused. prod also gets termination protection and a stack policy.",
            flow=["p_gh_stk"],
            pulse=["p_stk"],
        ),
        step(
            "Deployed code is verified",
            "After the auth-bff stack the script compares the CodeSha256 of the function with the SHA-256 of the uploaded package.",
            pulse=["p_stk"],
        ),
        step(
            "Hand-off values",
            "The job summary lists the user pool ID and both app client IDs. The owner copies them into the backend repositories; they are identifiers, not secrets.",
            flow=["p_gh_back"],
        ),
        step(
            "Build and upload the page",
            "flutter build web with the environment values (dev-only values are refused for prod), then aws s3 sync --delete to the web bucket.",
            flow=["p_gh_s3"],
        ),
        step(
            "Invalidate the cache",
            "A CloudFront invalidation of /* makes every edge fetch the new files.",
            flow=["p_gh_cf"],
        ),
        step(
            "Smoke tests",
            "The page title must come back through the domain, and POST /auth/refresh without a cookie must answer 401 JSON. There is no automatic rollback.",
            flow=["p_gh_cf", "~p_gh_cf"],
        ),
    ],
)
