# Provider staging handoff — 30 November 2026 (WIB)

Audience: PM and JogjaTrip developer. Scope: isolated Contract 0.2 providers, not a production release or final acceptance.

| Provider | Staging origin | Entity |
| --- | --- | --- |
| JogjaStay | https://jogjastay-interop-02.jogjawisata.workers.dev | lodging |
| JogjaTrans | https://jogjatrans-interop-02.jogjawisata.workers.dev | vehicle_rental |
| JogjaWisata | https://jogjawisata-interop-staging.vercel.app | tourist_attraction |

All six operations are relative to `/api/v1/interop`: GET capabilities, GET offers, POST holds, GET holds/{holdId}, POST holds/{holdId}/confirm, POST holds/{holdId}/release. Use a separate authorized staging partner credential for each provider. Never copy a production secret or use a production origin. For E8/E9 use only authorized synthetic resources, future dates, dummy customer data and simulation; verify the actual fixture before any write. The current Wisata deployment is provider-only: outbound catalogue, add-on and event-sync calls are deliberately disabled.

## Evidence

- All three HTTPS origins: 10 passed, 0 failed, read-only ingress [run 46293901504](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46293901504), before the latest Wisata redeploy. Health 200; missing/invalid credentials 401 with application JSON. Stay's legacy invalid-token code is INVALID_TOKEN; others UNAUTHORIZED.
- Stay/Trans historical official HTTPS checker: [run 45810713955](https://github.com/FaridAzis/jogjatrans-service/actions/runs/45810713955), 26/26 each on Nov 26. Not evidence for their latest candidate branches or current Trip credentials.
- Wisata latest isolated release: commit `8531991e7ee9055b30c77c1e488d26b0f0e14dce`, deployment `dpl_ALCiQLMXouWycDor5WZXfmWQ61e9`, READY, readiness 200 with durableStorage true, simulation true, contract 0.2.0. CI [46294291948](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46294291948): 175 tests, 13 subtests, browser job pass. Runtime text only; photos not included.
- Wisata previous release: authenticated capabilities and offers 200 with dedicated staging credentials. Not a complete canonical HTTPS transaction result. W2 remote Turso loopback checker [46230809706](https://github.com/FaridAzis/jogjawisata-service/actions/runs/46230809706) is not HTTPS certification.
- Canonical Contract 0.3 proposal [PR 43](https://github.com/Sapexxx/jogjatrip-itinerary/pull/43), reviewed head `2ec401e547a7c4dbb4a18f782823acb15d21e3d3`: [contract CI](https://github.com/Sapexxx/jogjatrip-itinerary/actions/runs/46295347192) 45 fixture checks and 8 tests pass; YAML parsing and references pass. Draft, not merged as of this checkpoint. Do not claim that providers implement approved 0.3.

## Remaining acceptance / handoff

| Gate | Status |
| --- | --- |
| Current authenticated Trip-to-provider capabilities and offers on all three | Not jointly verified |
| Current canonical HTTPS transaction checker on Wisata | Not verified |
| E8/E9 from actual Trip staging | Not verified |
| Canonical 0.3 approval and integration | Pending |
| Three origin checkout flows, cancellation, sync, full UI evidence | Not final |

Trip developer: configure the exact staging origins above and the individually authorized staging tokens in your secret store. Coordinate secure credential exchange with the provider operator; this document deliberately contains no secret. Start with authenticated GET capabilities/offers, record provider, contract, TTL, durableStorage, payment capability and HTTP status, and report any missing token separately from a provider fault. Do not treat a read-only pass as booking acceptance. Proceed to mutation acceptance only with explicit authorized synthetic inventory and approved test tooling. Share sanitized run links and correlation IDs, not credentials or personal data.

No production deployment, main merge, or approval of the canonical contract is implied by this handoff.
