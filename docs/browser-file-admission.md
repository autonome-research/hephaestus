# Operator browser file admission (bounded v1)

The visible **Properties → Project reference / scan file** control selects exactly
one local `File` and sends its bytes to the *current project's* authenticated
`POST /api/v1/files`. Composer-held images are unrelated and never uploaded by
this control. No model tool can register evidence. A successful receipt means
**registration**, not a successful CAD build, geometry validation, alignment,
scan check or manufacturing/clinical fitness. A file may be registered and
later fail a secure build; the UI does not turn this into a green check.

Wire contract: `application/octet-stream`, `Authorization: Bearer …`, a unique
UUIDv7 `Idempotency-Key`, `X-Heph-Filename` (ASCII safe leaf, 1–128 characters,
no `..`), `X-Heph-Kind: reference|import`, and `X-Heph-Units: mm|cm|m|in`
**required** for mesh/points and forbidden for references/STEP. No multipart,
query path, arbitrary host filename, or transparent retry. One upload at a time
per server; header count <=32, total header bytes <=4096, payload 1–8,388,608
actual streamed bytes (not merely `Content-Length`). Disconnects refuse;
failed registrations remove the temporary/target file. Identical registered
bytes and declaration are a no-op. A collision or replay with changed
metadata/bytes refuses without clobbering. If the response is lost, outcome is
**unknown**: only an explicit replay of the *same* selected file and key may
establish the ledger result; do not press ordinary Register with a new key.

References: `.txt`, `.md`, `.png`, `.jpg`, `.jpeg`; HTTP deliberately refuses
PDF pending a bounded document extractor. Imports: `.step`, `.stp`, `.stl`,
`.ply`, `.obj`, `.off`, `.xyz`. Extensions are not provenance or geometry proof:
core checks reference signatures and cheap import framing; secure build checks
mesh/STEP geometry inside the ordinary constrained executor, not the HTTP
event loop. Units do not infer scan orientation, reconstruction, mirroring or
clinical validity. Browser files have a tighter ceiling than the CLI's native
import limits. The registration response reports byte size, SHA-256, registry
identity and a replay flag. v1 has no HTTP reference/import list route; normal
headless `list_references` / `read_reference`, `heph reference list --json`,
`heph import list --json` and `heph scan … --units … --json` read the shared
core authorities.

Admission alone does **not** seed a part. To create editable geometry, the
operator can use the ordinary `heph import add --part …` for CLI ingress, or
create a **new** part from the existing `seed_part_script` template with
`ProjectStore.write_part(base_hash=None)`, refusing if the name exists. A build
of the seeded script must run in the supported secure executor; then separately
publish/read a linked GLB. Never overwrite an authored script, guess units or
interpret a registration receipt as a passed check.

Proof for this slice: the private Chromium/real serve lane, shared-core and CLI
byte/hash parity, securely built synthetic nonpatient cosmetic mesh, linked GLB
and visible viewport are recorded in
`/home/solarmonk/.cache/hephaestus-browser-file-admission-UdbXXkzX/integration/`.
This is **not** a full agent/model harness or a native agent-initiation path.
