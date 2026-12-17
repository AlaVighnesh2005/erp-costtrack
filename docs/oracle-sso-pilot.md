# Oracle single sign-on demonstration pilot

The Oracle Quick Action opens CostBridge in a new tab. The portal launch requests
an existing Oracle identity session with `prompt=none`. CostBridge exchanges a
one-time authorization code on the server and verifies the signed Oracle JWTs.
The browser verifies the resulting session cookie before opening **My Work**.
If Oracle requires sign-in, account selection, or consent, the launch ends on a
status page with instructions. Direct visits can use the regular sign-in flow.

## Oracle configuration

Use an isolated CostBridge deployment and database connected to the Fusion demo
instance. In the associated Oracle Identity Domain, create a confidential
application for this pilot and register the exact HTTPS callback
`https://<costbridge-host>/api/auth/oracle-sso/callback`.

This is a one-time setup per Fusion environment. A user with the identity
domain's application administration permissions can do it directly. Once the
application and launcher are configured, users can open CostBridge from Fusion
with their existing identity session, subject to the domain's sign-in policy.

- Enable Authorization Code and confirm support for PKCE S256 with the
  confidential client. The provider discovery must advertise S256.
- Configure client authentication with a signed client assertion. Use a dedicated
  RSA key of at least 2048 bits. Import its public certificate in Oracle, with
  the certificate alias matching the configured key ID. Keep the private key in
  the backend host's secret store as a mounted file.
- Authorize the required Fusion Applications resource and record the exact scope
  and audience. Validate the delegated access token in the demo tenant for both
  PPM and HCM. Verify that the identity domain can honor a silent request for
  the launch audience, including any consent required by tenant policy.
- Use the tenant's identity domain URL for discovery and match the signed issuer
  to the discovery `issuer` exactly. Oracle's default issuer can be shared across
  tenants even though discovery and signing keys come from the specific domain.
  The pilot expects
  Oracle's published `user_id` claim in both tokens, `sub_type=user` and
  `client_id` in the access token, and the configured Fusion scope in its `scope`
  claim. Confirm the signed identity claim that contains the Fusion username.
  This is `sub` by default and is configurable.

[Oracle Fusion OAuth setup](https://docs.oracle.com/en/cloud/saas/applications-common/26d/oaext/configure-oauth.html) ·
[Oracle access-token claims](https://docs.oracle.com/en-us/iaas/Content/Identity/api-getstarted/AccessToken.htm)

## CostBridge deployment

Serve the SPA and `/api/*` behind one HTTPS origin. For a split frontend and
backend deployment, route `/api/*` to the backend before the SPA catch-all and
build the frontend with `REACT_APP_BACKEND_URL=/`. Forward the browser cookies
and the backend's `Set-Cookie` headers. Deploy the backend before the frontend
and verify `/api/auth/oracle-sso/config` through that origin. Bypass caching for the authentication
routes. Keep callback query strings out of reverse-proxy, hosting and analytics
logs. The Uvicorn filter covers Uvicorn access logs only. Apply edge rate
limits to the public sign-in endpoints before opening the pilot to users.

Set these backend variables and restart the pilot.

| Setting | Value |
| --- | --- |
| `ORACLE_OIDC_ENABLED` | `1` |
| `ORACLE_OIDC_APP_ORIGIN` | Exact public HTTPS origin, without a trailing slash |
| `ORACLE_OIDC_DOMAIN` | HTTPS origin of the tenant's identity domain, where `/.well-known/openid-configuration` is served |
| `ORACLE_OIDC_ISSUER` | Exact `issuer` from Oracle's OpenID discovery |
| `ORACLE_OIDC_CLIENT_ID` | Registered OAuth client ID |
| `ORACLE_OIDC_FUSION_SCOPE` and `ORACLE_OIDC_FUSION_AUDIENCE` | Verified Fusion resource scope and audience |
| `ORACLE_OIDC_KEY_ID` and `ORACLE_OIDC_KEY_FILE` | Registered certificate alias and server-only private key file |
| `ORACLE_OIDC_USERNAME_CLAIM` | Signed ID-token claim matching the Fusion username, defaults to `sub` |
| `ORACLE_FUSION_BASE` | Demo Fusion HTTPS origin |
| `CORS_ORIGINS` | Include the exact CostBridge pilot origin |
| `ORACLE_PASSWORD_LOGIN_ENABLED` | `1` to keep regular sign-in on direct visits. Use `0` for an isolated SSO-only pilot. Defaults to off while SSO is enabled and on otherwise |

Provision pilot access before editing the Oracle Quick Action. New SSO accounts
start as **Awaiting access**. To preserve an existing CostBridge user's roles and
records, verify their identity with the demo administrator and set
`ORACLE_OIDC_ACCOUNT_LINKS` to a JSON object keyed by Oracle's signed
`user_id` directory identifier, with the existing Oracle username as the value.
Set links before the first SSO launch for those users. A saved binding must
continue to match. Changes to an established link require an audited review.
Authorize new SSO users through **Users & Roles**.

Point **Open CostBridge** under **Projects → Project Costs** to the pilot
`https://<costbridge-host>/api/auth/oracle-sso/launch` URL with no query parameters.
The interactive **Continue with Oracle Fusion** action uses `/start`. Confirm existing
authentication and direct bookmarks on the rollout target before publishing the
sandbox change. The session lasts at most as long as its delegated access token.
Users can reopen CostBridge from Oracle when it ends. For this pilot, automatic
sending has its own authorization. The browser's delegated token is never
copied to the scheduler.

Fusion also documents a **Secure Destination** option for registered external
applications. That option delivers a different JWT. Before using it for
CostBridge, confirm the expected issuer, application audience, verification
keys, replay controls and whether the token can authorize the required PPM and
HCM APIs as its subject. The portal launcher accepts the OAuth authorization
code flow above. [Fusion Secure Destination](https://docs.oracle.com/en/cloud/saas/applications-common/faaqa/how-do-i-secure-an-integrated-third-party-application.html)

## Demo acceptance

1. Sign into Fusion in a fresh browser, open the Quick Action, and verify that
   My Work opens under the expected user with no CostBridge password prompt.
2. On the same browser, switch from the pilot manager to a restricted user in
   Fusion and relaunch. Verify that both apps agree on the user, the former
   CostBridge session is revoked, and the restricted user sees only their
   authorized operations. Verify the tenant's sign-out and account-switch
   behavior with its actual identity provider before approving the launcher.
3. Compare PPM projects, tasks and project-team reads and the HCM worker lookup
   with each user's Oracle permissions. Check a denied write, then verify one
   authorized sandbox write and its Oracle audit identity. For cost staging,
   verify the Oracle receipt under **Manage Unprocessed Costs**.
4. Test denied consent, expired sign-in, an unlinked account, and CostBridge
   sign-out. Confirm unauthorized access stops before any Oracle request using
   a different identity.

Keep the production launcher on its existing destination until demo acceptance.
To roll back the pilot, restore the old URL and set `ORACLE_OIDC_ENABLED=0`
and `ORACLE_PASSWORD_LOGIN_ENABLED=1`. SSO sessions are declined when SSO is
disabled. Existing account links can be used when the same pilot resumes.
