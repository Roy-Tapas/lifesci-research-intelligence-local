# 0005: Verify users with the IAP JWT and calling services with Cloud Run IAM

## Status

Accepted

## Date

2026-12-14

## Context

Users sign in at IAP, which sits in front of the Gradio UI. The FastAPI API is a separate, internal Cloud Run service that owns authentication, session ownership and quotas ([C4 containers](../architecture/c4.md), [ADR 0002](0002-cloud-run-vs-gke.md)). Session isolation (AC-03 in the [acceptance criteria](../acceptance-criteria.md)) depends on the API knowing who the user is.

The API needs two separate answers: **which user** is asking, and **which service** is calling. Internal ingress answers neither.

Google's documentation was not checked for this ADR. Header names, claims and platform behaviour marked **[Confirm]** must be verified before implementation.

## Options considered

| Option | Strengths | Weaknesses |
|---|---|---|
| **UI passes the email in its own header** | Simple | The API cannot verify it; any caller that reaches the API can impersonate anyone |
| **IAP JWT only** | Verifiable user identity | Does not show that the UI is the caller |
| **Service ID token only, user named by the UI** | Verifiable caller | The UI is fully trusted to name the user |
| **IAP JWT in code, caller checked by Cloud Run IAM** | User and caller are each verified; no token verification code for the caller | The caller check depends on deployment configuration |
| **IAP JWT and ID token both verified in code** | Caller check does not depend on configuration alone | Repeats what Cloud Run does; Cloud Run may strip the token signature before the container sees it **[Confirm]** |
| **IAP in front of the API as well** | Google checks the user at the API | A second ingress and token flow for a service that users never call |

## Decision

Every request from the UI to the API carries two credentials. The API code verifies the user; Cloud Run IAM verifies the calling service.

**1. User identity: the IAP signed JWT.** The UI reads `x-goog-iap-jwt-assertion` **[Confirm]** from the user's incoming request and forwards it unchanged. The API checks:

- the signature, with IAP's published keys and the expected algorithm (ES256) **[Confirm]**;
- the audience, against the configured value for this environment. It names the resource IAP protects (the UI), not the API. The format differs between the load balancer in production and IAP directly on Cloud Run in dev and labs **[Confirm]**;
- the issuer (`https://cloud.google.com/iap`) **[Confirm]** and expiry.

The user is identified by the verified `sub` claim. `email` is used only for display and audit.

**2. Service identity: Cloud Run IAM.** The API service requires authentication, and only the UI service account is granted `roles/run.invoker` on it. The UI obtains a Google ID token for its own service account, with the API as audience, and sends it in `Authorization: Bearer`. Cloud Run checks it before the request reaches the container. The API code does not verify this token.

**Rejection.** A request missing either credential is rejected before any data access, model call or quota use. Cloud Run refuses a caller without a valid ID token or the invoker role (401 or 403 **[Confirm]**); the application never sees it, so the record is in Cloud Run's request logs **[Confirm]**. The API rejects a missing or invalid IAP JWT with 401 and records an audit event. There is no fallback from one credential to the other. The API ignores `x-goog-authenticated-user-*` headers and any user ID in the request body or query.

The IAP JWT check applies to all `/v1` routes, including the event stream. `/healthz` and `/readyz` are the only exception: platform probes have no user, so they return no user data.

**Local development** has no IAP or Cloud Run IAM. A test identity is allowed only through an explicit setting, and the API must refuse to start with it on Cloud Run.

## Consequences

### Positive

- The UI cannot invent a user: it can only forward an identity that IAP signed.
- Another workload cannot use a captured user token without also holding the UI's service identity.
- The API needs no login code and no stored secret.
- The caller check needs no application code.

### Negative

- The UI must forward the header on every call and never cache or share it between users.
- The IAP audience and the invoker grant are configuration for each environment.
- The service check is not in application code, a departure for this one control from the project rule that authentication lives there. Local tests cannot exercise it.
- The API depends on IAP's token format. A different sign-in method changes this check.

### Risks

- **Compromised UI.** It can reuse the tokens of users who are active, until they expire. Mitigation: short lifetime, a minimal UI service account and audit events. This risk remains.
- **Misconfiguration.** Allowing unauthenticated access, or granting invoke rights too widely, removes the service check without any error in the application. Project-level roles that include invoke permission also count **[Confirm]**. Mitigation: manage IAM in Terraform, review project-level grants and test the deployed service.
- **Gradio header access.** That the IAP header is available on every Gradio event, including queued and streamed ones, is **[Confirm]**.
- **Expiry during long sessions or runs.** IAP token lifetime and refresh behaviour are **[Confirm]**. The UI takes the header from the current request, not from the start of the session.
- **Token leakage.** Neither token may be written to logs or traces.

## Evidence (fill in later)

- Unit tests rejecting an IAP JWT that is missing, expired, has the wrong audience or issuer, or has a bad signature.
- On the deployed API, calls with no ID token and from another service account are refused.
- The API's IAM policy, including inherited grants, lets only the UI service account invoke it.
- A forged `x-goog-authenticated-user-email` header and a user ID in the body have no effect.
- AC-03: user B gets 404 for user A's session.
- Both checks pass end to end behind the load balancer and with IAP on Cloud Run.
- Logs and traces contain no tokens.

## Revisit when

- Reviewer access moves to Identity Platform, signed invite links or another method (design blueprint (private), ADR 0024).
- A second client calls the API, or the UI is replaced by a browser frontend.
- The API needs to act on a user's behalf with another service.
- Google changes IAP or Cloud Run authentication behaviour.
