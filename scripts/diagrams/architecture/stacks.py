# ruff: noqa: E501 - page text: each sentence stays on one line so a change shows as one line in a diff
"""Stacks scene and the "Stacks and resources" table.

build.py reads templates/stacks.json, every template and the nested stacks of the root template: each resource
must have exactly one entry in RESOURCES (its plain purpose and the node where the page shows it). The templates use
no Export/ImportValue: the values passed between stacks are read from the root template (nested parameters, and the
root parameter the deploy script fills from the certificate stack), and every pair there must have a line in LINKS
(and no line may exist without a pair).
"""

from typing import Any

from architecture.layout import OTH, U1, U2

# Unit -> slot of its node in the Stacks scene and what it is for. The key order is the page order (deploy order):
# the certificate stack of the Certificate workflow, then the root stack and its nested stacks in creation order.
UNITS: dict[str, dict[str, Any]] = {
    "cert": {
        "slot": U1(1),
        "desc": "The CloudFront certificate (us-east-1 only), the web alert topic and the two certificate expiry alarms. Created and updated by the Certificate workflow (scripts/cert_stack.py) before any deployment; the deployment only reads its CertificateArn output.",
    },
    "root": {
        "slot": U2(1, 90),
        "desc": "Root stack: only the three nested stacks, created in the order auth, auth-bff, frontend. Packaged with SAM and deployed through one change set that includes the nested change sets.",
    },
    "auth": {
        "slot": U2(0, 300),
        "desc": "Nested in the root: the Cognito user pool (two conditional definitions; prod keeps the pool if the stack is deleted), the confidential app client used by the BFF, the public app client of the command-line tools, and the client secret in Secrets Manager.",
    },
    "auth-bff": {
        "slot": U2(1, 300),
        "desc": "Nested in the root, SAM transform: function, function URL, role (with the baseline permissions boundary) and policy, log group, alert topic and the Errors and Throttles alarms. Gets the client ID and the secret ARN of auth through the root.",
    },
    "frontend": {
        "slot": U2(2, 300),
        "desc": "Nested in the root: web bucket, both origin access controls, the security headers policy, the distribution and the two invoke permissions of the BFF. No DNS record: the alias records go to the DNS contract after the root completes.",
    },
}

# (producer, consumer) -> short label and how the line is drawn. The pairs come from the root template; the step text
# names every parameter.
LINKS: dict[tuple[str, str], dict[str, Any]] = {
    ("root", "auth"): {
        "label": "nested",
        "fromSide": "b",
        "toSide": "t",
        "fromAt": 0.15,
        "labelAt": 0.6,
    },
    ("root", "auth-bff"): {"label": "nested", "fromSide": "b", "toSide": "t", "labelAt": 0.5},
    ("root", "frontend"): {
        "label": "nested",
        "fromSide": "b",
        "toSide": "t",
        "fromAt": 0.85,
        "labelAt": 0.6,
    },
    ("auth", "auth-bff"): {
        "label": "client, secret ARN",
        "fromSide": "b",
        "toSide": "b",
        "toAt": 0.3,
        "via": [[764, 410], [964, 410]],
        "labelAt": 0.5,
    },
    ("auth-bff", "frontend"): {
        "label": "function URL host",
        "fromSide": "b",
        "toSide": "b",
        "fromAt": 0.7,
        "toAt": 0.3,
        "via": [[1044, 450], [1204, 450]],
        "labelAt": 0.5,
    },
    ("cert", "frontend"): {
        "label": "certificate ARN",
        "fromSide": "r",
        "toSide": "b",
        "labelAt": 0.3,
    },
}

# Stacks and repositories outside this one shown in the Stacks scene (grey zone). Not part of the table.
OTHER: dict[str, dict[str, Any]] = {
    "s_addons": {
        "slot": OTH(160),
        "icon": "cfn-stack",
        "title": "Add-ons stack",
        "sub": "SAM artifacts",
        "detail": "Account add-ons repository: the shared artifacts bucket and the SSM parameter with its name. Must exist before the root stack can be packaged.",
    },
    "s_dns": {
        "slot": OTH(300),
        "icon": "route-53",
        "title": "DNS repo",
        "sub": "applies records",
        "detail": "The DNS repository reads the DNS contract this repository publishes in SSM (us-east-2, /oecalc/<env>/dns-contract/webpage: the certificate validation record and the A and AAAA alias records) and applies the records. This repository writes no DNS record.",
    },
    "s_shared": {
        "slot": OTH(440),
        "icon": "cfn-stack",
        "title": "Shared edge",
        "sub": "API hostname",
        "detail": "shared-resources repository: the API hostname, its certificate and the backend records (published to the DNS repository through its own contract). Not deployed or read by this repository.",
    },
}

# Steps of the Stacks scene, in deploy order. Each step lists the units it lights (an empty list lights only "pulse");
# the build adds the inputs.
STEPS: list[dict[str, Any]] = [
    {
        "units": ["cert"],
        "title": "cert (us-east-1)",
        "text": "Created by the Certificate workflow, not by the deployment. Its validation record goes to the DNS contract; once the DNS repository applies it, ACM issues the certificate. The deployment stops unless it is ISSUED.",
    },
    {
        "units": ["root"],
        "title": "root (us-east-2, SAM package)",
        "text": "Packaged with SAM into the add-ons artifacts bucket and sent as one root change set that includes the nested change sets. The guard refuses any replacement or removal before anything runs.",
        "pulse": ["s_addons"],
    },
    {
        "units": ["auth"],
        "title": "Nested: auth",
        "text": "The pool, both app clients and the secret, which CloudFormation fills from the client secret at deploy time.",
    },
    {
        "units": ["auth-bff"],
        "title": "Nested: auth-bff (SAM)",
        "text": "The BFF function and its URL, role, logs and alarms; after the deploy the function code hash is checked against the uploaded package.",
    },
    {
        "units": ["frontend"],
        "title": "Nested: frontend",
        "text": "Bucket, distribution and invoke permissions. The function name is rebuilt from the naming parameters, not read from auth-bff.",
    },
    {
        "units": [],
        "title": "Records by the DNS repository",
        "text": "After the root completes, the deploy script publishes the A and AAAA alias records of the web domain (target: the distribution) as the alias kind of the DNS contract. The DNS repository applies them.",
        "pulse": ["s_dns", "s_frontend"],
    },
    {
        "units": "all",
        "title": "The whole set",
        "text": "Two top-level stacks per environment: stk-useast2-oecalc-web-<env> with three nested stacks, and stk-useast1-oecalc-web-cert-<env>. Destroy (dev only) deletes the root, then the certificate stack, then the contract. The table below lists every resource of the templates.",
    },
]

# Every resource of every template: (plain purpose, node id where the page shows it, "" when it is not drawn).
RESOURCES: dict[str, dict[str, tuple[str, str]]] = {
    "root": {
        "AuthStack": ("Nested stack of the auth template, created first.", "s_auth"),
        "AuthBffStack": ("Nested stack of the auth-bff template (SAM), after auth.", "s_auth-bff"),
        "FrontendStack": ("Nested stack of the frontend template, last.", "s_frontend"),
    },
    "auth": {
        "UserPoolNonProd": (
            "The user directory of the page outside prod (created only when EnvType is not prod): email as username, users created by the owner only, 12-character passwords; deleted with the stack.",
            "s_cog",
        ),
        "UserPoolProd": (
            "The same user directory in prod (created only when EnvType is prod), with deletion protection and Retain: it stays if the stack is deleted.",
            "s_cog",
        ),
        "AppClient": (
            "Confidential app client with a secret, used only by the BFF (password sign-in and refresh, tokens 1 hour, refresh 24 hours).",
            "s_cog",
        ),
        "PublicAppClient": (
            "Public app client without a secret for the websocket command-line tool and its e2e tests; never used by the BFF.",
            "o_cog",
        ),
        "AppClientSecret": (
            "Holds the confidential client secret, read by the BFF at cold start; never a parameter or an output.",
            "s_sec",
        ),
        "AppClientSecretPolicy": (
            "Resource policy of the secret: denies any access without TLS and blocks public policies.",
            "s_sec",
        ),
    },
    "cert": {
        "Certificate": (
            "TLS certificate of the environment domain for CloudFront, validated by DNS: the validation record is applied by the DNS repository from the contract.",
            "l_acm",
        ),
        "AlertsTopic": ("Web alert topic in us-east-1 for the certificate alarms.", "o_topic"),
        "AlertsTopicPolicy": (
            "Lets only CloudWatch of this account publish to the topic, over TLS.",
            "o_topic",
        ),
        "AlertsEmailSubscription": (
            "E-mails the certificate alerts to the owner (SUPPORT_EMAIL).",
            "o_topic",
        ),
        "CertificateExpiry30dAlarm": (
            "Warns when the certificate has 30 days or less left.",
            "o_alarm",
        ),
        "CertificateExpiry7dAlarm": (
            "Warns when the certificate has 7 days or less left.",
            "o_alarm",
        ),
    },
    "auth-bff": {
        "FunctionLogGroup": (
            "JSON request logs of the BFF, 30 days in dev and 365 in prod.",
            "s_logs",
        ),
        "FunctionRole": (
            "Execution role of the BFF function, with the baseline permissions boundary.",
            "s_bff",
        ),
        "FunctionRolePolicy": (
            "Lets the BFF write its own logs, read the one client secret and, when tracing is active, send X-Ray traces.",
            "s_bff",
        ),
        "AuthBffFunction": (
            "The backend for frontend: login, refresh and logout against Cognito, holding the refresh token in an HttpOnly cookie.",
            "s_bff",
        ),
        "FunctionUrl": (
            "HTTPS endpoint of the function with AWS_IAM authorization; the second origin of CloudFront.",
            "s_bff",
        ),
        "AlertsTopic": (
            "BFF alert topic in us-east-2, because an alarm can only notify a topic of its own Region.",
            "f_topic",
        ),
        "AlertsTopicPolicy": (
            "Lets only CloudWatch of this account publish to the topic, over TLS.",
            "f_topic",
        ),
        "AlertsEmailSubscription": (
            "E-mails the BFF alerts to the owner (SUPPORT_EMAIL).",
            "f_topic",
        ),
        "ErrorsAlarm": ("Raises an alert on any function error in 5 minutes.", "f_alarm"),
        "ThrottlesAlarm": (
            "Raises an alert on any throttled call in 5 minutes (no reserved concurrency).",
            "f_alarm",
        ),
    },
    "frontend": {
        "WebBucket": ("Private, versioned bucket holding the compiled Flutter page.", "l_s3"),
        "WebBucketPolicy": (
            "Only this distribution may read the objects; any access without TLS is denied.",
            "l_s3",
        ),
        "WebOriginAccessControl": (
            "Makes CloudFront sign its reads from the web bucket (SigV4).",
            "l_cf",
        ),
        "BffOriginAccessControl": (
            "Makes CloudFront sign the /auth/* requests to the BFF function URL (SigV4).",
            "s_cf",
        ),
        "SecurityHeadersPolicy": (
            "Adds HSTS, nosniff, frame DENY, the referrer policy and the Content Security Policy to every response.",
            "l_cf",
        ),
        "Distribution": (
            "The single public entry point: page from the bucket, /auth/* to the BFF, custom domain, app page on 403 and 404, web ACL in prod.",
            "l_cf",
        ),
        "BffInvokeFunctionUrlPermission": (
            "Allows only this distribution to call the BFF function URL.",
            "s_bff",
        ),
        "BffInvokeFunctionPermission": (
            "Allows only this distribution to invoke the BFF function through its URL.",
            "s_bff",
        ),
    },
}
