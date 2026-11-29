"""A tiny fake of the LinkedIn pages the driver touches, modelled on LinkedIn's live markup as
inspected on 2026-11-27 (the "SDUI" redesign): hashed classes only, the person's name in an <h2>
whose nearest <section> is the top card, Connect as a labelled <a>, the More menu in a floating
portal, and the classic messaging overlay rendered inside an OPEN shadow root (div#interop-outlet).

Trap pages check the driver's safety rules (wrong-person Connect, InMail compose, sidebar
buttons). It is NOT proof the live selectors are current: use app.bot.selfcheck for that.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RECORDED: list[dict] = []

NAV = ('<header class="ekfjtu ekfjts"><nav class="ekfkvc ekfg3i"><ul>'
       '<li><a href="/feed/">Home</a></li>'
       '<li><a href="/messaging/" aria-label="Messaging, 0 new notifications">Messaging</a></li>'
       '<li><a href="/notifications/" aria-label="Notifications, 1 new notification">Notifications</a></li>'
       '<li><button aria-label="More">More</button></li>'   # a nav "More" that must never be clicked
       '</ul></nav></header>')

JS = r"""
<script>
function rec(kind, data){ fetch('/record', {method:'POST', body: JSON.stringify(Object.assign({kind}, data || {}))}); }
function openDialog(html){ const d=document.createElement('div'); d.className='artdeco-modal'; d.setAttribute('aria-modal','true');
  d.innerHTML=html + '<button aria-label="Dismiss" onclick="this.closest(\'.artdeco-modal\').remove()">x</button>';
  document.body.appendChild(d); return d; }
function connectFlow(name, variant){
  if (variant==='email'){ openDialog('<p>To verify this member knows you, please enter their email to connect.</p><input type=email>'); return; }
  if (variant==='legacy'){  // pre-Nov-2026: role=dialog, "Add a note" button, textarea
    const d = openDialog('<h2>Add a note to your invitation?</h2>'+
      '<button aria-label="Add a note" id=addnote>Add a note</button>'+
      '<button aria-label="Send without a note" id=sendbare>Send without a note</button>');
    d.setAttribute('role', 'dialog');
    d.querySelector('#sendbare').onclick=()=>finish(d, name, '', variant);
    d.querySelector('#addnote').onclick=()=>{
      d.innerHTML='<textarea name="message" id="custom-message" maxlength=300></textarea>'+
        '<button aria-label="Send invitation" id=send>Send</button>';
      d.querySelector('#send').onclick=()=>finish(d, name, d.querySelector('textarea').value, variant);
    };
    return;
  }
  // Nov 2026 live markup: native <dialog>, "Add a note" is a link, the note is a ProseMirror editor
  const d = document.createElement('dialog');
  d.innerHTML='<h2>Add a note to your invitation?</h2><p>Personalize your invitation to <b>'+name+'</b> by adding a note.</p>'+
    '<a href="/in/x/" id=addnote><span><span>Add a note</span></span></a>'+
    '<button id=sendbare>Send without a note</button><button aria-label="Dismiss" id=x>x</button>';
  document.body.appendChild(d); d.show();
  d.querySelector('#x').onclick=()=>d.remove();
  d.querySelector('#sendbare').onclick=()=>finish(d, name, '', variant);
  d.querySelector('#addnote').onclick=(ev)=>{
    ev.preventDefault();
    d.innerHTML='<h2>Add a note to your invitation</h2><p>Premium LinkedIn members are more likely to accept invitations that include a personal note.</p>'+
      '<div role="textbox" contenteditable="true" class="tiptap ProseMirror"></div><span id=cnt>0/300</span>'+
      '<button id=cancel>Cancel</button><button id=send>Send</button><button aria-label="Dismiss" id=x2>x</button>';
    const ed = d.querySelector('[role=textbox]');
    ed.addEventListener('input', () => { d.querySelector('#cnt').textContent = ed.innerText.trim().length + '/300'; });
    d.querySelector('#cancel').onclick=()=>d.remove();
    d.querySelector('#x2').onclick=()=>d.remove();
    d.querySelector('#send').onclick=()=>finish(d, name, ed.innerText.trim(), variant);
  };
}
function finish(d, name, note, variant){
  d.remove();
  if (variant==='limit'){ openDialog('<p>You’ve reached the weekly invitation limit</p>'); return; }
  rec('invite', {name, note});
  const b=document.querySelector('#connect'); if(b){ b.setAttribute('aria-label','Pending, click to withdraw invitation sent to '+name); b.textContent='Pending'; b.style.display='inline'; }
  const t=document.createElement('div'); t.textContent='Invitation sent'; document.body.appendChild(t);
}
function openPortalMenu(items){
  document.querySelectorAll('[data-portal-menu]').forEach(m => m.remove());
  const wrap=document.createElement('div'); wrap.setAttribute('data-floating-ui-portal','');
  wrap.setAttribute('data-portal-menu',''); wrap.innerHTML='<div role="menu">'+items+'</div>';
  document.body.appendChild(wrap);
}
function openPendingMenu(name, first){
  openPortalMenu('<a role="menuitem" href="#">Send profile in a message</a>'+
    '<a role="menuitem" href="#" aria-label="Pending, click to withdraw invitation sent to '+name+'" onclick="rec(\'withdraw_click\');return false">Pending</a>'+
    '<a role="menuitem" href="#">Report '+first+'</a>');
}
function openMenu(name, first, withConnect){
  openPortalMenu('<a role="menuitem" href="#" onclick="rec(\'inmail_click\');return false">Message '+first+'</a>'+
    (withConnect ? '<div role="menuitem" id="connect" aria-label="Invite '+name+' to connect" onclick="connectFlow(\''+name+'\', \'\')">Connect</div>'
                 : '<div role="menuitem" onclick="rec(\'wrong_click\')">Remove connection</div>')+
    '<div role="menuitem" aria-label="Follow '+name+'">Follow</div>');
}
// ---- classic messaging overlay inside an open shadow root ----
function overlayRoot(){
  let host=document.getElementById('interop-outlet');
  if(!host){ host=document.createElement('div'); host.id='interop-outlet'; document.body.appendChild(host);
    const sr=host.attachShadow({mode:'open'});
    sr.innerHTML='<div id="interop-outlet-main"><div class="application-outlet__overlay-container">'+
      '<aside id="msg-overlay" class="msg-overlay-container"></aside></div></div>'; }
  return host.shadowRoot.querySelector('#msg-overlay');
}
function openBubble(title, opts){
  opts = opts || {};
  const o=document.createElement('div'); o.className='msg-overlay-conversation-bubble';
  o.innerHTML='<header class="msg-overlay-bubble-header"><h2 class="msg-overlay-bubble-header__title">'+title+'</h2></header>'+
    (opts.banner ? '<p>'+opts.banner+'</p>' : '')+
    (opts.subject ? '<input name="subject" placeholder="Subject (required)">' : '')+
    '<div class="msg-s-message-list"></div>'+
    '<div class="msg-form__contenteditable" contenteditable="true" role="textbox" aria-label="Write a message"></div>'+
    '<button class="msg-form__send-button" type="submit">Send</button>'+
    '<button aria-label="Close your conversation with '+title+'">x</button>';
  overlayRoot().appendChild(o);
  const box=o.querySelector('[role=textbox]');
  box.addEventListener('input', ()=>{ if(box.innerText.trim()) rec('typed', {title}); });
  o.querySelector('.msg-form__send-button').onclick=()=>{
    const subj = o.querySelector('input[name=subject]');
    rec('message', {name: title, text: box.innerText, subject: subj ? subj.value : null});
    const m=document.createElement('p'); m.textContent=box.innerText; o.querySelector('.msg-s-message-list').appendChild(m);
    box.innerHTML=''; };
  o.querySelector('[aria-label^=Close]').onclick=()=>o.remove();
}
const THREADS = {
  focused: [["Old Friend","Sounds great, let's talk Tuesday",true],["Jane Doe","You: Hi Jane, love what Acme is doing.",false]],
  other:   [["Recruiter Spam","Quick question about your hiring",true]],
};
function renderList(tab){
  const ov=overlayRoot(); let list=ov.querySelector('.msg-overlay-list-bubble');
  if(!list){ list=document.createElement('div'); list.className='msg-overlay-list-bubble'; ov.appendChild(list); }
  list.innerHTML='<button id="msg-overlay-list-bubble-header__button" class="msg-overlay-bubble-header__button">Messaging</button>'+
    (localStorage.getItem('overlayOpen')==='1' ?
      '<div role="tablist"><button role="tab" aria-selected="'+(tab==='focused')+'" data-tab="focused">Focused</button>'+
      '<button role="tab" aria-selected="'+(tab==='other')+'" data-tab="other">Other</button></div>'+
      '<section class="msg-overlay-list-bubble__content">'+THREADS[tab].map((t,i)=>
        '<div class="msg-overlay-list-bubble__convo-item--v2 msg-conversation-listitem__link" id="overlay-conversation-card-ember'+i+'">'+
        '<div class="msg-conversation-card"><div class="msg-overlay-list-bubble__convo-card-content'+(t[2]?' msg-overlay-list-bubble__convo-card-content--unread':'')+'">'+
        '<h3 class="msg-conversation-listitem__participant-names msg-conversation-card__participant-names">'+t[0]+'</h3>'+
        '<div class="msg-overlay-list-bubble__message-snippet-container--narrow-two-line"><p class="msg-overlay-list-bubble__message-snippet--v2">'+t[1]+'</p></div>'+
        '</div></div></div>').join('')+'</section>' : '');
  list.querySelector('#msg-overlay-list-bubble-header__button').onclick=()=>{
    localStorage.setItem('overlayOpen', localStorage.getItem('overlayOpen')==='1' ? '0' : '1'); rec('overlay_toggle'); renderList('focused'); };
  list.querySelectorAll('[role=tab]').forEach(b => b.onclick=()=>renderList(b.dataset.tab));
  list.querySelectorAll('.msg-conversation-listitem__link').forEach(r => r.onclick=()=>rec('thread_opened'));
}
</script>"""


# Hidden dialogs exist on real pages (messaging); the driver must never pick these.
DECOYS = ('<div role="dialog" style="display:none"><p>Add a note to your invitation?</p>'
          '<button>Send</button><textarea></textarea></div>')


def page(title, body, extra_js=""):
    return (f"<!doctype html><html><head><title>{title}</title></head><body>{NAV}{body}"
            f"{JS}<script>overlayRoot();{extra_js}</script>{DECOYS}</body></html>")


def profile(name, degree="2nd", buttons="", headline="Head of Ops", extra_js=""):
    """Nov 2026 layout: <h2> name; its nearest <section> is the card; a sidebar full of other
    people's Connect/Message buttons lives in the same <main>."""
    return page(f"(2) {name} | LinkedIn", f"""
<main><section aria-label="Primary content"><div>
  <section componentkey="topcard-1"><div><div><div componentkey="x"><h2>{name}</h2></div></div>
      <span>· {degree}</span></div>
    <p>{headline}</p><a href="/in/x/overlay/contact-info/">Contact info</a>
    <div class="ekfabc">{buttons}</div></section>
  <section componentkey="activity"><h2>Activity</h2>
    <button aria-label="Follow {name}" onclick="rec('wrong_click',{{}})">Follow</button></section>
</div></section>
<aside aria-label="Aside"><section><h2>More profiles for you</h2>
  <button aria-label="Invite Someone Else to connect" onclick="rec('wrong_click',{{}})">Connect</button>
  <a aria-label="Message Sidebar Person" href="#" onclick="rec('wrong_click',{{}});return false">Message</a>
</section></aside></main>""", extra_js)


def connect_link(name, variant="", label=None):
    label = label or f"Invite {name} to connect"
    return (f'<a id="connect" href="https://www.linkedin.com/" aria-label="{label}" '
            f'onclick="event.preventDefault(); connectFlow(\'{name}\', \'{variant}\')">Connect</a>')


def more_menu(name, first, connect=True):
    """The card's More button; its menu opens in a floating portal at <body> level (outside the card).
    "Message <first>" there is an InMail for non-connections and must never be clicked."""
    return (f'<button type="button" aria-label="More" '
            f'onclick="openMenu(\'{name}\', \'{first}\', {str(connect).lower()})"></button>')


def message_link(on_click):
    return f'<a href="/messaging/compose/?profileUrn=x" onclick="event.preventDefault(); {on_click}">Message</a>'


PAGES = {
    "/feed/": page("Feed | LinkedIn", "<main>feed</main>", "renderList('focused');"),
    # an open conversation bubble (with its own Send button) sits on the page while inviting
    "/in/jane-doe/": profile("Jane Doe", buttons=connect_link("Jane Doe") + '<a href="/talent/x">View in Recruiter</a>'
                             + more_menu("Jane Doe", "Jane"), extra_js="openBubble('Somebody Else');"),
    "/in/menu-person/": profile("Menu Person", buttons='<button aria-label="Follow Menu Person">Follow</button>'
                                + more_menu("Menu Person", "Menu")),
    # card Connect labelled for somebody else: must never be clicked
    "/in/mismatch-person/": profile("Mismatch Person", buttons=connect_link("Mismatch Person", label="Invite Somebody Else to connect")),
    "/in/friend/": profile("Old Friend", degree="1st", buttons=message_link("openBubble('Old Friend')")
                           + more_menu("Old Friend", "Old", connect=False)),
    # says 1st but still offers Connect (stale badge / layout mix-up): must not be messaged
    "/in/fake-first/": profile("Fake First", degree="1st", buttons=connect_link("Fake First") + message_link("openBubble('Fake First')")),
    # Message opens an InMail-style compose with a Subject field
    "/in/subject-person/": profile("Subject Person", degree="1st", buttons=message_link("openBubble('Subject Person', {subject:true})")),
    # Message opens somebody else's conversation window
    "/in/wrong-window/": profile("Wrong Window", degree="1st", buttons=message_link("openBubble('Another Person')")),
    # Nov 2026: the card shows Message + View in Recruiter; the pending invite is only under More
    "/in/menu-pending/": profile("Menu Pending", buttons=message_link("rec('inmail_click')")
                                 + '<a href="/talent/x">View in Recruiter</a>'
                                 + """<button type="button" aria-label="More" onclick="openPendingMenu('Menu Pending', 'Menu')"></button>"""),
    # free Open Profile: Message on a 2nd-degree card opens an InMail-style compose that says it's free
    "/in/open-person/": profile("Open Person", buttons=connect_link("Open Person") + message_link(
        "openBubble('Open Person', {subject: true, banner: 'This message is free because Open Person has an Open Profile.'})")),
    # Message would cost an InMail credit: must NOT type, must fall back to the invite
    "/in/credit-person/": profile("Credit Person", buttons=connect_link("Credit Person") + message_link(
        "openBubble('Credit Person', {subject: true, banner: 'Uses 1 InMail credit · 4 InMail credits left'})")),
    "/in/pending-person/": profile("Pending Person", buttons=(
        '<a aria-label="Pending, click to withdraw invitation sent to Pending Person" href="#">Pending</a>')),
    "/in/email-person/": profile("Email Person", buttons=connect_link("Email Person", "email")),
    "/in/limit-person/": profile("Limit Person", buttons=connect_link("Limit Person", "limit")),
    "/in/follow-only/": profile("Follow Only", buttons='<button aria-label="Follow Follow Only">Follow</button>'),
    "/in/recruiter-self/": profile("Recruiter Self", degree="", headline="Recruiting at Acme",
                                   buttons='<button>Open to</button><button>Add profile section</button>'),
    # pre-redesign layout (h1 in the top card section), kept to cover the fallback
    "/in/legacy-person/": (f"<!doctype html><html><head><title>Legacy Person | LinkedIn</title></head><body>{NAV}<main>"
                           '<section class="artdeco-card"><h1>Legacy Person</h1><span class="dist-value">· 2nd</span>'
                           '<div><button id="connect" aria-label="Invite Legacy Person to connect" '
                           'onclick="connectFlow(\'Legacy Person\', \'legacy\')">Connect</button></div></section>'
                           f"</main>{JS}</body></html>"),
    "/in/restricted-me/": page("LinkedIn", "<main><h1>Your account has been restricted</h1></main>"),
    "/mynetwork/invite-connect/connections/": page("Connections | LinkedIn", """<main>
        <div data-testid="lazy-column">
          <div componentkey="ConnectionCard_0-friend"><a href="https://www.linkedin.com/in/friend/">Old Friend</a></div>
          <div componentkey="ConnectionCard_1-Jane-Doe"><a href="https://www.linkedin.com/in/Jane-Doe/">Jane Doe</a></div>
        </div>
        <section><h2>People you may know</h2><a href="https://www.linkedin.com/in/stranger/">Stranger</a></section>
        </main>"""),
    "/checkpoint/challenge/": "<!doctype html><html><body><h1>Let's do a quick security check</h1></body></html>",
    "/uas/login": "<!doctype html><html><body><h1>Sign in</h1></body></html>",
}
REDIRECTS = {"/in/logged-out/": "/uas/login", "/in/challenged/": "/checkpoint/challenge/",
             "/in/me/": "/in/recruiter-self/"}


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
            self.wfile.write(b"<html><head><title>Page not found | LinkedIn</title></head><body><main>"
                             b"<h1>This page doesn't exist</h1></main></body></html>")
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
