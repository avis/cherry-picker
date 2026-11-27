"""A tiny fake of the LinkedIn pages the driver touches, modelled on LinkedIn's
accessible markup (aria-labels, roles). Lets the real Playwright driver run end to end
without a LinkedIn account. It is NOT proof the live selectors are current: use
app.bot.selfcheck against the real site for that."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RECORDED: list[dict] = []

NAV = '<header class="global-nav" id="global-nav"><a href="/feed/">Home</a></header>'

JS = """
<script>
function rec(kind, data){ fetch('/record', {method:'POST', body: JSON.stringify({kind, ...data})}); }
function openDialog(html){ const d=document.createElement('div'); d.setAttribute('role','dialog');
  d.innerHTML=html + '<button aria-label="Dismiss" onclick="this.closest(\\'[role=dialog]\\').remove()">x</button>';
  document.body.appendChild(d); return d; }
function connectFlow(name, variant){
  if (variant==='email'){ openDialog('<p>To verify this member knows you, please enter their email to connect.</p><input type=email>'); return; }
  const d = openDialog('<h2>Add a note to your invitation?</h2>'+
    '<button aria-label="Add a note" id=addnote>Add a note</button>'+
    '<button aria-label="Send without a note" id=sendbare>Send without a note</button>');
  d.querySelector('#sendbare').onclick=()=>finish(d, name, '', variant);
  d.querySelector('#addnote').onclick=()=>{
    d.innerHTML='<textarea name="message" id="custom-message" maxlength=300></textarea>'+
      '<button aria-label="Send invitation" id=send>Send</button>';
    d.querySelector('#send').onclick=()=>finish(d, name, d.querySelector('textarea').value, variant);
  };
}
function finish(d, name, note, variant){
  d.remove();
  if (variant==='limit'){ openDialog('<p>You\\u2019ve reached the weekly invitation limit</p>'); return; }
  rec('invite', {name, note});
  const b=document.querySelector('#connect'); if(b){ b.setAttribute('aria-label','Pending, click to withdraw invitation sent to '+name); b.textContent='Pending'; b.style.display='inline'; }
  const t=document.createElement('div'); t.textContent='Invitation sent'; document.body.appendChild(t);
}
function openMessage(name){
  const o=document.createElement('div'); o.className='msg-overlay-conversation-bubble';
  o.innerHTML='<div class="msg-form__contenteditable" contenteditable="true" role="textbox" aria-label="Write a message"></div>'+
    '<button class="msg-form__send-button" type="submit">Send</button>'+
    '<button aria-label="Close your conversation with '+name+'">x</button>';
  document.body.appendChild(o);
  o.querySelector('.msg-form__send-button').onclick=()=>{ const box=o.querySelector('[role=textbox]');
    rec('message', {name, text: box.innerText}); box.innerHTML=''; };
  o.querySelector('[aria-label^=Close]').onclick=()=>o.remove();
}
</script>"""


def profile(name, degree="2nd", buttons="", extra=""):
    return f"""<!doctype html><html><body>{NAV}
<main>
  <section class="artdeco-card"><h1>{name}</h1><span class="dist-value">· {degree}</span>
    <div class="actions">{buttons}</div></section>
  <section><h2>People also viewed</h2>
    <button aria-label="Invite Someone Else to connect" onclick="rec('wrong_click',{{}})">Connect</button></section>
</main>
<aside><button aria-label="Invite Sidebar Person to connect" onclick="rec('wrong_click',{{}})">Connect</button></aside>
{extra}{JS}</body></html>"""


def connect_btn(name, variant=""):
    return f'<button id="connect" aria-label="Invite {name} to connect" onclick="connectFlow(\'{name}\', \'{variant}\')">Connect</button>'


PAGES = {
    "/feed/": f"<!doctype html><html><body>{NAV}<main>feed</main></body></html>",
    "/in/jane-doe/": profile("Jane Doe", buttons=connect_btn("Jane Doe")),
    "/in/menu-person/": profile("Menu Person", buttons=(
        '<button aria-label="Follow Menu Person">Follow</button>'
        '<div class="artdeco-dropdown"><button aria-label="More actions" '
        'onclick="this.nextElementSibling.classList.add(\'artdeco-dropdown__content--is-open\');'
        'this.nextElementSibling.style.display=\'block\'">More</button>'
        '<div class="artdeco-dropdown__content" style="display:none">'
        '<div role="button" id="connect" aria-label="Invite Menu Person to connect" '
        'onclick="connectFlow(\'Menu Person\', \'\')">Connect</div></div></div>')),
    "/in/friend/": profile("Old Friend", degree="1st", buttons=(
        '<button aria-label="Message Old Friend" onclick="openMessage(\'Old Friend\')">Message</button>')),
    "/in/pending-person/": profile("Pending Person", buttons=(
        '<button aria-label="Pending, click to withdraw invitation sent to Pending Person">Pending</button>')),
    "/in/email-person/": profile("Email Person", buttons=connect_btn("Email Person", "email")),
    "/in/limit-person/": profile("Limit Person", buttons=connect_btn("Limit Person", "limit")),
    "/in/follow-only/": profile("Follow Only", buttons='<button aria-label="Follow Follow Only">Follow</button>'),
    "/in/restricted-me/": f"<!doctype html><html><body>{NAV}<main><h1>Your account has been restricted</h1></main></body></html>",
    "/mynetwork/invite-connect/connections/": f"""<!doctype html><html><body>{NAV}<main><ul>
        <li><a href="/in/friend/">Old Friend</a></li><li><a href="https://www.linkedin.com/in/Jane-Doe/">Jane Doe</a></li>
        </ul></main></body></html>""",
    "/messaging/": f"""<!doctype html><html><body>{NAV}<main><ul>
      <li class="msg-conversation-listitem"><a class="msg-conversation-listitem__link" href="/messaging/thread/2-AAA/">
        <div class="msg-conversation-card__convo-item-container--unread">
        <h3 class="msg-conversation-listitem__participant-names">Old Friend</h3>
        <p class="msg-conversation-card__message-snippet">Sounds great, let's talk Tuesday</p></div></a></li>
      <li class="msg-conversation-listitem"><a class="msg-conversation-listitem__link" href="/messaging/thread/2-BBB/">
        <h3 class="msg-conversation-listitem__participant-names">Jane Doe</h3>
        <p class="msg-conversation-card__message-snippet">You: Hi Jane, love what Acme is doing.</p></a></li>
    </ul></main></body></html>""",
    "/checkpoint/challenge/": "<!doctype html><html><body><h1>Let's do a quick security check</h1></body></html>",
    "/uas/login": "<!doctype html><html><body><h1>Sign in</h1></body></html>",
}
REDIRECTS = {"/in/logged-out/": "/uas/login", "/in/challenged/": "/checkpoint/challenge/"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in REDIRECTS:
            self.send_response(302)
            self.send_header("Location", REDIRECTS[path])
            self.end_headers()
            return
        body = PAGES.get(path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"<html><body><h1>This page doesn't exist</h1></body></html>")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        RECORDED.append(json.loads(self.rfile.read(n) or b"{}"))
        self.send_response(204)
        self.end_headers()


def start(port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"
