# Media storyboard — frontend-neutral MVP

Branch: `feature/media-storyboard`. This is an **opt-in experimental feature**.
It provides a reusable media-selection service, a standalone browser editor,
and a Lucy HandlerV2 tool. It does **not** create a Reel or publish photos.
It does not require any change to gptChum: Gwen can return the `editor_url`
to a chat frontend that displays links.

## Boundaries

- `src/media_storyboard.py`: account-owned storyboard service, no Flask or LLM use.
- `src/media_storyboard_web.py`: secure-ish capability URL editor and thumbnail/API adapter.
- `src/handlers/media_storyboard_handler.py`: tool adapter, subject to the
  existing agent/context allowlists and eventual MCP adapter.
- `image_description`: owns the manifest format and later performs the Reel
  rendering. The v1 source adapter uses the Marie-Parie prepared Reel batch
  folder, but the HTTP and HandlerV2 APIs are not Marie-Parie-specific.

## Configuration

No accounts are enabled by default. Add a per-account explicit workspace map
in Lucy's **private** configuration (`config.local.json`, not public config):

```json
{
  "media_storyboard_workspaces": {
    "junwin": "/home/junwin/Pictures/marie-parie"
  }
}
```

Only grant an additional account a workspace that it is authorised to edit.
Do not map unrelated accounts to one shared workspace accidentally. A batch ID
alone never permits access without the account's explicit configured root.

The storyboard manifest is stored at
`<workspace>/storyboards/batch-xxxxxxxxxxxx.json`, compatible with
`image_description` PR #45. Prepared images are under
`<workspace>/prepared/reel/batch-xxxxxxxxxxxx/*.jpg`.
Images are never renamed, deleted, or modified by the editor.

To let an agent access the handler, explicitly add `media_storyboard` to
its `allowed_tools`. Merely registering a tool grants no agent permissions.
The MCP exposure, if enabled later, needs its own reviewed allowlist.

## Agent workflow

1. Lucy exports photos to the correct account-authorised workspace, then
   `image_description` prepares the images.
2. Gwen calls `media_storyboard(action="create", batch="batch-...", storyboard_id=null)`.
3. Gwen displays the exact returned `editor_url`, without rebuilding the hostname.
4. The user reviews the actual thumbnails, changes order or includes/excludes,
   then clicks **Save storyboard**.
5. Gwen calls `media_storyboard(action="get", batch=null, storyboard_id="<id>")`
   to confirm the saved selection before rendering.
6. `image_description` (PR #45) uses the saved manifest on subsequent batch
   Reel renders. Existing Reels without storyboards retain filename ordering.

`action="list"` allows retrieval after chat resets.

## HTTP UI / API

The link uses a cryptographically random bearer capability, analogous to
the existing Marie-Parie preview links. Treat it as a secret.

- `GET /media/storyboard/<token>/`: HTML editor.
- `GET /media/storyboard/<token>/api`: JSON manifest and SHA.
- `PUT /media/storyboard/<edit-token>/api`: body
  `{"storyboard": {...}, "expected_sha": "<sha256>"}` — optimistic save.
- `GET /media/storyboard/<token>/image/<filename>`: constrained JPEG thumbnail.

A view token can inspect but cannot save. Saves must preserve the inventory
exactly once, may reorder or disable existing items, and must keep at least one
image enabled. Stale SHA updates return 409. The server never exposes arbitrary
filesystem paths or a general-purpose file browser.

Security caveats for production review:
- The capability URL is a bearer credential: use HTTPS when accessed remotely,
  and do not put it in logs or external link tracking.
- Account-to-workspace mapping is explicit administrative authorization.
- Tokens currently persist; add explicit token revocation/expiry policies before
  exposing the UI to broadly untrusted users.
- Keep this separate from public website publication and production updates.

## Test plan

```bash
pytest -q tests/test_media_storyboard.py
pytest -q
```

Manual end-to-end test: prepare six Reel images, open the editor in gptChum,
change ordering, disable one image, Save, reload, confirm the saved manifest,
then render using image_description PR #45 and check the resulting five-image
sequence and expected duration. Verify read-only URLs cannot PUT and changing
accounts does not expose another account's collections.

Future source adapters can support personal publishing collections, including
original uploads. Future HTTP frontends or MCP tools should call the same
account-scoped service rather than reimplement the manifest format.

## Browser authentication

The app-wide Lucy API-key middleware explicitly exempts **only the registered
`media_storyboard` blueprint**. Each storyboard route independently verifies
the high-entropy view or edit capability before serving content or saving.
Regular API endpoints (including `/ask`) still require `X-API-Key` or Bearer
authentication. Unknown paths are not exempt merely because they start with
`/media/storyboard/`.

This is necessary because browsers opening a link or loading image thumbnails
do not automatically attach Lucy's API-key header. A 401 with `Provide a valid
API key` on a valid storyboard URL indicates a Lucy process still running
pre-fix code (restart/reload Lucy after updating the branch). A bad token
should instead receive a 404, or a 403 for attempted edits with a view-only
token.


## Natural-aspect storyboard thumbnails

The storyboard editor defaults to a **natural-aspect preview** within a
maximum 280-pixel-high thumbnail area. The HTTP image route prefers the
matching original photograph from the authorised batch's `incoming/`
directory, stripping only the `NNN-` preparation prefix and matching the
original filename stem. If no unique, regular original is available, it
safely falls back to the prepared Reel JPEG. Symlinked sources and files
outside the account's workspace are not served.

The manifest continues to reference the exact prepared filename; neither
storyboard ordering nor Reel rendering is affected by the display choice.
The later `Natural | 4:3 | Reel` view-mode toggle is intentionally deferred:
it should be a frontend preference, not a manifest change.
