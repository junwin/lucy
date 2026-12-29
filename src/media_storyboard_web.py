"""Frontend-agnostic browser storyboard: token-scoped, no global media mounts."""
from io import BytesIO

from flask import Blueprint, Response, current_app, jsonify, request, send_file
from PIL import Image, ImageOps

from src.media_storyboard import MediaStoryboardService, StoryboardError

storyboard_blueprint = Blueprint("media_storyboard", __name__)


def _service():
    return MediaStoryboardService(current_app.config["lucy_config"])


def _headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; img-src 'self'; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; connect-src 'self'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    )
    return response


def _error(error, status=404):
    return _headers(jsonify({"ok": False, "error": str(error)})), status


# Inline, transport-independent editor can later be replaced by any frontend.
EDITOR = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Media storyboard</title>
<style>
:root{color-scheme:light;font:16px system-ui,sans-serif;background:#faf9f7;color:#242424}
body{max-width:1080px;margin:auto;padding:1.2rem}h1{margin-bottom:.2rem}
p{color:#555}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(205px,1fr));gap:1rem}
.card{background:white;border:1px solid #ddd;border-radius:12px;padding:.8rem;box-shadow:0 1px 3px #ddd}
.card[aria-grabbed="true"]{opacity:.5}
.thumb{display:flex;align-items:center;justify-content:center;width:100%;height:280px;background:#eee;border-radius:6px;overflow:hidden;margin-bottom:.5rem}
.thumb img{display:block;max-width:100%;max-height:100%;width:auto;height:auto;object-fit:contain}
.name{overflow-wrap:anywhere;font-size:.85rem}.summary{font-size:.83rem;color:#555}
.actions{display:flex;gap:.3rem;align-items:center;flex-wrap:wrap}
button{cursor:pointer;padding:.45rem .65rem;border:1px solid #888;border-radius:6px;background:white}
button.primary{background:#252525;color:white;margin:1rem 0}
button:disabled{opacity:.35}label{font-size:.86rem}#message{min-height:1.4rem}
</style></head><body>
<h1>Media storyboard</h1><p>Drag photographs into order, or use the arrows. Untick a photo to leave it out without deleting it.</p>
<p id="message" role="status" aria-live="polite">Loading…</p>
<div id="cards" class="grid"></div><button id="save" class="primary" type="button">Save storyboard</button>
<script>
(() => {
  'use strict';
  const cards = document.getElementById('cards'), status = document.getElementById('message');
  const save = document.getElementById('save');
  let board, sha, dragIndex = -1;
  const api = './api';
  const say = txt => status.textContent = txt;
  const text = (tag, value, cls) => {
    const node = document.createElement(tag); node.textContent = value;
    if (cls) node.className = cls; return node;
  };
  function move(a,b) {
    if (a===b || a<0 || b<0 || b>=board.images.length) return;
    const [entry] = board.images.splice(a,1); board.images.splice(b,0,entry); draw();
  }
  function displayName(filename) {
    // image_description prefixes prepared exports with their ORIGINAL order.
    // Keep that stored identity for the manifest, but show the actual source
    // filename next to the current storyboard position.
    return filename.replace(/^\d{3}-(?=.+\.(?:jpe?g|png)$)/i, '');
  }
  function draw() {
    cards.replaceChildren();
    board.images.forEach((entry,i) => {
      const card = document.createElement('div'); card.className='card';
      card.draggable = true; card.setAttribute('role','group'); card.setAttribute('aria-label','Image '+(i+1));
      const photo = document.createElement('img');
      photo.src='./image/'+encodeURIComponent(entry.filename); photo.alt=entry.summary || entry.filename;
      photo.loading='lazy';
      const thumb = document.createElement('div'); thumb.className='thumb';
      thumb.append(photo); card.append(thumb);
      const heading = text('strong', (i+1)+'. '+displayName(entry.filename), 'name');
      heading.title = 'Stored filename: '+entry.filename;
      card.append(heading);
      if (entry.summary) card.append(text('p', entry.summary, 'summary'));
      const controls=document.createElement('div');controls.className='actions';
      const check=document.createElement('input'); check.type='checkbox';check.checked=entry.enabled;
      check.id='include-'+i; check.addEventListener('change',()=>{entry.enabled=check.checked;say('Unsaved changes')});
      const label=document.createElement('label');label.htmlFor=check.id;label.textContent='Include';
      controls.append(check,label);
      for(const [title,delta] of [['↑',-1],['↓',1]]) {
        const button=document.createElement('button');button.type='button';button.textContent=title;
        button.setAttribute('aria-label', delta<0?'Move earlier':'Move later');
        button.disabled=i+delta<0||i+delta>=board.images.length;
        button.addEventListener('click',()=>{move(i,i+delta);say('Unsaved changes')});
        controls.append(button);
      }
      card.append(controls);
      card.addEventListener('dragstart',ev=>{dragIndex=i;ev.dataTransfer.effectAllowed='move'});
      card.addEventListener('dragover',ev=>{ev.preventDefault()});
      card.addEventListener('drop',ev=>{ev.preventDefault();move(dragIndex,i);dragIndex=-1;say('Unsaved changes')});
      cards.append(card);
    });
  }
  async function load() {
    try {
      const response=await fetch(api,{cache:'no-store'});
      const data=await response.json();
      if(!response.ok) throw Error(data.error || 'Cannot load storyboard');
      board=data.storyboard;sha=data.sha256;draw();say('Review the images and save any changes.');
    }catch(error){say('Could not load storyboard: '+error.message);save.disabled=true}
  }
  save.addEventListener('click',async()=>{
    if(!board) return;
    save.disabled=true;say('Saving…');
    try{
      const response=await fetch(api,{method:'PUT',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({storyboard:board,expected_sha:sha})});
      const data=await response.json();
      if(!response.ok) throw Error(data.error || 'Save failed');
      sha=data.sha256;board=data.storyboard;draw();say('Storyboard saved. Return to your chat to create the Reel.');
    }catch(error){say('Could not save: '+error.message)}finally{save.disabled=false}
  });
  load();
})();
</script></body></html>"""


@storyboard_blueprint.route("/media/storyboard/<token>/", methods=["GET"])
def storyboard_page(token):
    try:
        _service().from_token(token)
        return _headers(Response(EDITOR, content_type="text/html; charset=utf-8"))
    except (StoryboardError, OSError):
        return _error("Storyboard not found")


@storyboard_blueprint.route("/media/storyboard/<token>/api", methods=["GET", "PUT"])
def storyboard_data(token):
    try:
        service = _service()
        state = service.from_token(token, editing=request.method == "PUT")
        if request.method == "GET":
            return _headers(jsonify(service.get(state["id"], state["owner"])))
        if not request.is_json:
            return _error("Expected JSON", 415)
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _error("Invalid JSON", 400)
        result = service.save(state["id"], state["owner"],
                              payload.get("storyboard"), payload.get("expected_sha"))
        return _headers(jsonify(result))
    except StoryboardError as exc:
        return _error(exc, 409 if "changed" in str(exc) else 403)


@storyboard_blueprint.route("/media/storyboard/<token>/image/<path:filename>", methods=["GET"])
def storyboard_image(token, filename):
    try:
        service = _service()
        state = service.from_token(token)
        board = service.get(state["id"], state["owner"])["storyboard"]
        names = [entry["filename"] for entry in board["images"]]
        if filename not in names:
            raise StoryboardError("Image not found")
        photo = service.thumbnail_source(state["id"], state["owner"], filename)
        with Image.open(photo) as source:
            preview = ImageOps.exif_transpose(source).convert("RGB")
            # thumbnail() preserves the natural aspect and never upscales
            # small originals (unlike ImageOps.contain).
            preview.thumbnail((720, 720), Image.Resampling.LANCZOS)
            output = BytesIO()
            preview.save(output, format="JPEG", quality=82)
        output.seek(0)
        return _headers(send_file(output, mimetype="image/jpeg"))
    except (StoryboardError, OSError, ValueError):
        return _error("Image not found")
