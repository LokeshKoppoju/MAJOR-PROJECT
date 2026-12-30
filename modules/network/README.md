# Smart Parking — Network <-> PMS Transport Ready Bundle

Contains the real HTTP Network -> PMS transport implementation.

- Parking Network: HTTPPMSAdapter + environment selection + facility credential loading.
- PMS: HMAC machine-auth endpoints + persistent replay protection.
- Existing MockPMSAdapter is preserved.
- Existing frozen baseline tests are not modified.

For Kaggle, upload this bundle and copy the two module directories into `/kaggle/working/`.

Development integration settings:

Network:
`PMS_ADAPTER_MODE=http`
`PMS_ALLOW_INSECURE_HTTP=true`
`PMS_ALLOW_LOCAL_DESTINATIONS=true`

PMS:
`NETWORK_CREDENTIAL_ID=<Network credential reference>`
`NETWORK_CREDENTIAL_SECRET=<same raw secret>`
