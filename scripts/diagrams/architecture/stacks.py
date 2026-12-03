# ruff: noqa: E501 - page text: each sentence stays on one line so a change shows as one line in a diff
"""Stacks scene and the "Stacks and resources" table.

build.py reads templates/stacks.json and every template: each resource of a template must have
exactly one entry in RESOURCES (its plain purpose and the node where the page shows it). The templates use no
Export/ImportValue: the values passed between stacks are read from CONSUMES in scripts/cfn_deploy.py, and every pair
there must have a line in LINKS (and no line may exist without a pair).
"""

from typing import Any

from architecture.layout import OTH, U1, U2

# Unit -> slot of its node in the Stacks scene (the Region zone the stack is deployed in) and what it is for.
UNITS: dict[str, dict[str, Any]] = {
    "auth": {
        "slot": U2(0, 90),
        "desc": "Cognito user pool, the confidential app client used by the BFF, the public app client of the command-line tools, and the client secret in Secrets Manager. First, because the BFF needs the client and the secret.",
    },
    "cert": {
        "slot": U1(1),
        "desc": "The CloudFront certificate (us-east-1 only), the web alert topic and the two certificate expiry alarms. Before frontend, which needs the certificate.",
    },
    "auth-bff": {
        "slot": U2(1, 250),
        "desc": "SAM stack of the BFF: function, function URL, role and policy, log group, alert topic and the Errors and Throttles alarms. Needs the client ID and the secret of auth.",
    },
    "frontend": {
        "slot": U2(2, 410),
        "desc": "Web bucket, both origin access controls, the security headers policy, the distribution, the two invoke permissions of the BFF and the A and AAAA records. Last: it needs the certificate and the function URL host.",
    },
}

# (producer, consumer) -> short label and how the line is drawn. The pairs come from cfn_deploy.CONSUMES; the step text names every parameter.
LINKS: dict[tuple[str, str], dict[str, Any]] = {
    ("auth", "auth-bff"): {
        "label": "client, secret",
        "fromSide": "r",
        "toSide": "t",
        "labelAt": 0.3,
    },
    ("auth-bff", "frontend"): {
        "label": "function, URL host",
        "fromSide": "r",
        "toSide": "t",
        "labelAt": 0.3,
    },
    ("cert", "frontend"): {
        "label": "certificate ARN",
        "fromSide": "r",
        "toSide": "b",
        "labelAt": 0.4,
    },
}

# Stacks of other repositories shown in the Stacks scene (grey zone). Not part of the table.
OTHER: dict[str, dict[str, Any]] = {
    "s_addons": {
        "slot": OTH(160),
        "title": "Add-ons stack",
        "sub": "SAM artifacts",
        "detail": "Account add-ons repository: the shared artifacts bucket and the SSM parameter with its name. Must exist before the auth-bff stack can be packaged.",
    },
    "s_shared": {
        "slot": OTH(300),
        "title": "Shared edge",
        "sub": "API hostname",
        "detail": "shared-resources repository: the API hostname, its certificate and the weighted records of the backends. Not deployed or read by this repository.",
    },
}

# Steps of the Stacks scene, in deploy order. Each step lists the units it lights; the build adds the inputs.
STEPS: list[dict[str, Any]] = [
    {
        "units": ["auth"],
        "title": "auth (us-east-2)",
        "text": "The pool, both app clients and the secret, which CloudFormation fills from the client secret at deploy time.",
    },
    {
        "units": ["cert"],
        "title": "cert (us-east-1)",
        "text": "Certificate, alert topic and expiry alarms. The deploy waits up to 30 minutes for the DNS validation.",
    },
    {
        "units": ["auth-bff"],
        "title": "auth-bff (us-east-2, SAM)",
        "text": "Built and packaged with SAM into the add-ons artifacts bucket; after the deploy the function code hash is checked.",
    },
    {
        "units": ["frontend"],
        "title": "frontend (us-east-2)",
        "text": "Bucket, distribution, invoke permissions and DNS records. The certificate must be ISSUED for the environment domain before the change set is created.",
    },
    {
        "units": "all",
        "title": "The whole set",
        "text": "Four stacks per environment, named stk-<region>-oecalc-<unit>-<env>; destroy (dev only) runs them in reverse. List one with aws cloudformation list-stack-resources --stack-name <name>; the table below lists every resource of the templates.",
    },
]

# Every resource of every template: (plain purpose, node id where the page shows it, "" when it is not drawn).
RESOURCES: dict[str, dict[str, tuple[str, str]]] = {
    "auth": {
        "UserPool": (
            "The user directory of the page: email as username, users created by the owner only, 12-character passwords, deletion protection in prod.",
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
            "TLS certificate of the environment domain for CloudFront, validated by DNS in the existing zone.",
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
        "FunctionRole": ("Execution role of the BFF function.", "s_bff"),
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
        "WebRecordA": ("IPv4 alias of the environment domain to the distribution.", "l_r53"),
        "WebRecordAAAA": ("IPv6 alias of the environment domain to the distribution.", "l_r53"),
    },
}
