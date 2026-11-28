# Ordinary project-check freshness

`GET /parts/{part}/checks` measures the **whole** project, not the selected
part. Its shared CLI/core `CheckReport.input_identity` is compared with the
read-only `GET /checks/inputs` `{identity, fresh}` projection. A selected part's
fresh build is necessary for its display, but cannot validate project checks.

## Consumed authority

`core/checks/inputs.py` captures the ordinary report's input closure:

- Complete `parts/*.py` census, source identities, current immutable build
  bundle pointers and last-failure pointers. A bundle binds geometry, full
  selector namespace, effective build parameters and evaluated declarations.
- Current build artifact and source-map availability/version. Source maps
  supply published tag placements. No BRep is loaded by the identity endpoint.
- All `checks/*.py` filenames/content hashes. The report runs an immutable
  `CheckSet.capture()` bundle and verifies its files equal this capture.
- Live manifest/globals identity, consumed-hc projection, and imported source
  files recorded by each build. Existing `Publisher.freshness` guards remain.
  Direct config edits cannot be laundered through an unreconciled hc projection:
  consumers additionally require matching audited globals and effective project
  parameters (evaluated defaults plus current manifest overrides).
- Publication records `project_params_declaration` for this cheap validation.
  Legacy hc-consuming bundles without it are unverified until an explicit
  rebuild. This does **not** declare their selected geometry stale.

Ordinary reports do **not** inject assembly/pose/sweep, import-target-diff or
CAM-program resolvers, material densities, or registries. Those facade calls
refuse; they do not secretly consult CURRENT assembly or CAM state. Static
placements embedded in the build/source map **are** consumed and bound. The
separate `project=True` CLI snapshot/program mode retains its existing snapshot
contract and does not receive this ordinary identity. CAM recorded GET UNKNOWN
remains separate and cannot become clean through ordinary checks.

Unbuilt parts are represented as absent bundles, not omitted from the census.
A check addressing their missing geometry errors; unrelated unbuilt parts do
not invent geometry or prevent unrelated declared predicates from being read.
Failed builds do not replace last-good geometry, but source freshness and
failure-pointer changes invalidate previous report eligibility.

## Coherence and cost

Two matching scans validate acquisition. The report uses only captured immutable
build bundles, verifies the captured check bundle, then repeats acquisition and
rejects any identity/freshness change after measurement. Successful rebuilds
racing measurement cannot pass merely because every final build is fresh.
Identity includes filesystem versions as well as content hashes, detecting
edit/revert races. This is optimistic validation against normal filesystem/CAS
writers, not a filesystem lock or a defense against privileged timestamp/store
forgery. Content-addressed artifacts are the existing immutable store authority.

Identity reads are bounded to 1,024 parts, 1,024 check files and 32 MiB cumulative
source/config/import bytes per scan. They perform no geometry execution,
check-set reconciliation, publication, build or provider call. Errors and limits
refuse rather than reporting an empty clean identity.

## Browser lease

While observed, cheap identity reads run every 5 seconds with a 4-second request
timeout. Eligibility requires a successful, non-fetching, fresh response whose
**request start** is less than 8 seconds old; a 1-second timer expires it. Thus a
responsive foreground UI loses unvalidated green within **9 seconds**, normally
at the next poll. Suspended browsers cannot promise wall-clock rendering; on
resumption the expired lease fails closed. Loading, errors, timeout and missing
identity never count as green.

Expensive reports are cached by part plus full server input identity, not by
selected artifact or `all builds fresh`. The identity key is retained while a
cheap poll is pending/unavailable, so slow reports are not aborted/restarted on
every poll. Eligibility and query identity are separate. A report with a
mismatched identity refuses; late old responses/errors stay in their own keys.
No automatic POST, rebuild, prompt resend, provider fallback or uncertain retry
is introduced. Historical pins, camera, drafts, model/effort and held images are
not changed by these read guards.
