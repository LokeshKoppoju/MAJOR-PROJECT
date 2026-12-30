# ParkFlow HTTPS staging boundary

This profile protects the three browser surfaces for controlled staging. It does
not make the parking/payment/barrier simulator a production deployment. Keep
the default local launch and Compose profiles on loopback; use this opt-in
profile only when operating the HTTPS edge described here.

## Environment and network layout

Set the following in the gateway and both portal processes. The launcher that
runs the local simulator may still use its existing APP_ENV=development
setting for the internal demo adapters; PARKFLOW_WEB_MODE is the separate
browser security boundary.

```dotenv
PARKFLOW_WEB_MODE=staging
PARKFLOW_CUSTOMER_ORIGIN=https://customer.parking.example
PARKFLOW_AGENCY_ORIGIN=https://agency.parking.example
PARKFLOW_ADMIN_ORIGIN=https://admin.parking.example
PARKFLOW_TLS_EDGE_KEY=<generated-secret>
PARKFLOW_PORTAL_BRIDGE_KEY=<different-generated-secret>
```

Use real, distinct DNS hostnames with trusted staging certificates. A port is not
a browser cookie boundary. Generate two different URL-safe secrets, for example
with `python -c "import secrets; print(secrets.token_urlsafe(48)); print(secrets.token_urlsafe(48))"`
in a private terminal; do not log or commit the values. The TLS edge needs
only PARKFLOW_TLS_EDGE_KEY, not the portal bridge key. Start the gateway on
127.0.0.1:8000, agency on 127.0.0.1:3001 and admin on 127.0.0.1:3002. Keep PMS,
Network, PAC and all simulator/diagnostic ports unexposed. Ensure the network
allows clients to reach only the intended HTTPS reverse proxy and any explicit
VPN/IP allowlist; keep staff/admin ingress restricted. Start each Uvicorn
process with `--no-proxy-headers`; never configure a client-controlled
forwarded-header trust list. If an existing launcher omits the flag, run the
staging gateway and portal processes explicitly with the flag or use an
equivalent private process supervisor.

Local-only GET /health remains available on all three browser processes for
readiness; gateway POST /commands/open remains available for the authenticated
PMS/PAC callback. API documentation paths are not published in staging. The latter still independently
checks BARRIER_CONTROLLER_TOKEN. Do not publish the callback path at the edge.
The gateway can alternatively verify a genuine direct ASGI TLS connection;
portal-to-gateway calls still use the private fixed HTTP loopback address, so
terminate TLS at the edge for the standard three-process setup.

## Run the bundled private HTTPS reference edge

Use this for an on-machine HTTPS staging test without Nginx, Caddy, or a
container. It binds to **127.0.0.1 only** and does not publish a network service.
The reference edge requires all three HTTPS origins to use the same port. For
example, set the app origins to these names and map them to 127.0.0.1 in your
local DNS/hosts configuration:

```dotenv
PARKFLOW_CUSTOMER_ORIGIN=https://customer.parking.test:8443
PARKFLOW_AGENCY_ORIGIN=https://agency.parking.test:8443
PARKFLOW_ADMIN_ORIGIN=https://admin.parking.test:8443
```

1. Put the staging browser settings from above in the gateway/portal
   environment or the private launcher .env. Use the project's existing
   simulator configuration and start the internal stack with
   `python -m scripts.start_services --env-file /absolute/path/to/private.env`
   from the repository root. Use a clean staging database, not the primary data
   directory of a live deployment. Wait for the localhost health checks.
2. In a separate process environment set PARKFLOW_WEB_MODE=staging, the three
   matching origins, and the matching PARKFLOW_TLS_EDGE_KEY. Also set
   PARKFLOW_EDGE_TLS_CERT and PARKFLOW_EDGE_TLS_PRIVATE_KEY to **absolute**
   paths outside the source checkout. The edge does not need the portal
   bridge key or simulator/deployment secrets. The certificate must be trusted
   by the test client and valid for all three DNS names (SANs). Never distribute
   the private key or disable client certificate verification.
3. Run `python -m deployment.https_edge` from the repository root. Open the
   three exact HTTPS origins. The TLS edge's listener is private and the three
   app listeners are also private. It forwards fixed assets and scoped API
   routes only and explicitly filters client request headers before adding the
   server-generated edge proof. It rejects redirects with an upstream Location
   and does not relay raw app documentation, internal health, or PMS callbacks.

The bundled edge is a reference, not a recommendation to expose Uvicorn to
the internet. A managed reverse proxy or equivalent controls must handle
external TLS renewal, concurrency limits and access restrictions.

## Example TLS edge

Example Nginx structure for the agency hostname. Replicate the block for the
customer and admin with the corresponding names and ports. Store the edge
secret in a restricted include owned by the operator, with the single directive
`proxy_set_header X-ParkFlow-TLS-Edge "<your secret>";`. Do not forward a value
from the request and never use this include on an HTTP listener.

```nginx
server {
    listen 443 ssl;
    server_name agency.parking.example;
    ssl_certificate /secure/path/agency.fullchain.pem;
    ssl_certificate_key /secure/path/agency.key;
    if ($http_host != "agency.parking.example") { return 421; }

    location = /commands/open { return 404; }

    location / {
        client_max_body_size 100k;
        proxy_pass http://127.0.0.1:3001;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header Forwarded "";
        proxy_set_header X-Forwarded-For "";
        proxy_set_header X-Forwarded-Host "";
        proxy_set_header X-Forwarded-Port "";
        proxy_set_header X-Forwarded-Proto "";
        proxy_set_header X-Forwarded-Scheme "";
        proxy_set_header X-Forwarded-SSL "";
        proxy_set_header X-Real-IP "";
        proxy_set_header X-ParkFlow-Portal-Bridge "";
        proxy_set_header X-ParkFlow-Portal-Surface "";
        include /secure/path/parkflow-edge-secret.conf;
    }
}
```

Configure a default vhost that rejects unrecognized hosts. Either disable HTTP,
or redirect to explicitly named HTTPS vhosts without adding the secret. Do not
rewrite the browser Origin or trust X-Forwarded-*; the gateway/portals reject
generic forwarding fields in staging. If using a non-default HTTPS port, include
it consistently in the application origins and TLS vhost checks. Avoid a
container-network proxy that appears non-loopback: the edge proof is only
accepted from a real loopback ASGI peer.

## What the application enforces

- Exact Host on all public staging traffic. HTTPS is established only by the
  ASGI transport or the scoped loopback edge proof; generic forwarding fields
  are never used. State-changing browser API requests require their own
  canonical HTTPS Origin. Read requests reject conflicting Origins and
  cross-origin fetch metadata.
- Browser session cookies use Secure, HttpOnly, SameSite=Strict and a host-only
  scope; cookie expiry uses the same attributes. Customer, agency and admin
  routes and login roles are kept on the correct surface.
- Portal bridge calls carry a separate credential, are restricted to loopback
  and approved API paths, and remain subject to normal session, CSRF and
  tenant/role checks. Portal bridges do not send the TLS key upstream.
- Browser responses get no-store, restrictive cross-origin defaults and HSTS
  once HTTPS has been established. The shared theme and pinned offline QR
  decoder are served from fixed same-origin paths; camera is available on the
  agency UI and microphone on the customer UI.

## Before using staging

Test all three real TLS hostnames, guest and authenticated paths, sign-out,
password-change and browser refresh, a valid booking with sandbox payment,
and scanner permission on approved devices. Verify wrong Host, wrong/missing
Origin on browser writes and replay of a cookie on the wrong surface all fail.
Check that browsers show no mixed-content warnings. Put coarse IP/client rate
limits at the TLS edge: application counters intentionally see the shared
loopback address behind the proxy, not an untrusted forwarded identity. Do not
count unit/ASGI checks as verification of a real edge, TLS certificate lifecycle,
Windows deployment, payment provider, or barrier hardware.
