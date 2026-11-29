"""A tiny fake of the Juicebox pages the reader opens, modelled on app.juicebox.ai as inspected
2026-11-27. Generated classes only; rows are found structurally.

/project/P1/search?search_id=S1     37 people, 15 per page, "Matches (37)", Prev 1 2 3 Next
/project/P1/search?search_id=EMPTY  0 matches
/project/P1/search?search_id=CODE   login asks for a verification code after the password
/project/P1/shortlist               "Shortlist (50)", 20 rows/page, "1–20 of 50", icon "Next page" button
/project/P1/eren?view=sourcing      Agent: "Leads awaiting approval (3)" (default, must NOT be read) and
                                    "Profiles approved (25)" (= &leadsTab=contacted), scroll box loading 10 rows per scroll
/search/<token>                     public share snapshot: first 30 of 37, no total, "Edit Search" trap
All project pages show the login dialog (email -> Continue -> password -> Continue, with a
"Continue with Google" trap) until logged in.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PEOPLE = [{"name": f"Person {chr(65 + i // 26)}{chr(97 + i % 26)}", "slug": f"person-{i}",
           "headline": f"Engineer {i} at Company {i}", "initials": i % 3 == 0} for i in range(37)]
SHORTLIST = [{"name": f"Short {chr(65 + i // 26)}{chr(97 + i % 26)}", "slug": f"short-{i}"} for i in range(50)]
AWAITING = [{"name": f"Wait {c}", "slug": f"awaiting-{i}"} for i, c in enumerate(["Aa", "Bb", "Cc"])]
APPROVED = [{"name": f"Okay {chr(65 + i)}{chr(97 + i)}", "slug": f"approved-{i}"} for i in range(25)]
LOG: list = []

COMMON = r"""
const loggedIn = () => document.cookie.includes('jb=1');
function loginDialog(after){
  document.getElementById('app').innerHTML = '<div role="dialog"><h1>Log in to Juicebox</h1>'+
    '<button type="button" onclick="fetch(\'/log?google\')">Continue with Google</button>'+
    '<input type="email" placeholder="Email"><button type="submit" id="c1">Continue</button>'+
    '<button type="button">Continue with SSO</button><p>This site is protected by reCAPTCHA.</p></div>';
  document.getElementById('c1').onclick = () => {
    const d = document.querySelector('[role=dialog]');
    d.insertAdjacentHTML('beforeend', '<input type="password" placeholder="Password"><button type="submit" id="c2">Continue</button>');
    document.getElementById('c1').remove();
    document.getElementById('c2').onclick = () => {
      if (MODE === 'CODE') { d.innerHTML = '<h1>Log in to Juicebox</h1><p>Enter the code we emailed you</p><input autocomplete="one-time-code">'; return; }
      fetch('/log?login'); document.cookie = 'jb=1; path=/'; setTimeout(after, 150);
    };
  };
}
function card(p){
  return '<div class="MuiBox-root css-1lydoba"><div class="css-av">'+(p.initials ? '<span>'+p.name.split(' ').map(w=>w[0]).join('')+'</span>' : '<img alt="">')+'</div>'+
    '<div class="flex min-w-0"><a href="/project/P1/search?search_id=S1&contact=c'+p.slug+'&expanded=true"><img alt=""></a>'+
    '<p class="MuiTypography-root css-ae0wjv">'+p.name+'</p><p class="css-1lhp336">San Francisco, California, United States</p>'+
    '<a href="https://linkedin.com/in/'+p.slug+'" role="button" data-slot="tooltip-trigger"><svg></svg></a>'+
    '<button>Hide</button><div>'+p.headline+'</div><span>Jul 2024 – Present</span></div></div>';
}
function row(p, summary){
  return '<tr><td><input type="checkbox"></td><td>'+p.name+'</td><td><a href="https://linkedin.com/in/'+p.slug+'" aria-label="LinkedIn"><svg></svg></a></td>'+
    '<td>Acme</td><td>Staff Software Engineer</td><td>'+(summary || '')+'</td></tr>';
}
"""

SEARCH = r"""
function render(page){
  if (!loggedIn()) return loginDialog(() => render(1));
  const list = MODE === 'EMPTY' ? [] : PEOPLE, pages = Math.max(1, Math.ceil(list.length / 15));
  const rows = list.slice((page - 1) * 15, page * 15);
  if (MODE === 'S1') localStorage.setItem('lastPage', page);  // Juicebox reopens the last page viewed
  const from = (page - 1) * 15 + 1, to = Math.min(list.length, page * 15);
  document.getElementById('app').innerHTML = '<h3>Matches ('+list.length+')</h3><div class="results">'+rows.map(card).join('')+'</div>'+
    (list.length ? '<p>'+from+' - '+to+' of '+list.length+'</p>' : '')+
    '<div class="pager"><button class="MuiButton-root" '+(page===1?'disabled':'')+' id="prev">Prev</button>'+
    Array.from({length: pages}, (_, i) => '<button class="MuiButton-root" data-p="'+(i+1)+'">'+(i+1)+'</button>').join('')+
    '<button class="MuiButton-root" id="next" '+(page===pages?'disabled':'')+'>Next</button></div>';
  document.querySelectorAll('[data-p]').forEach(b => b.onclick = () => setTimeout(render, 150, Number(b.dataset.p)));
  document.getElementById('prev').onclick = () => setTimeout(render, 150, page - 1);
  document.getElementById('next').onclick = () => { fetch('/log?page' + (page + 1)); document.querySelector('.results').innerHTML = '';
    setTimeout(render, 200, page + 1); };
}
setTimeout(render, 150, MODE === 'S1' ? Number(localStorage.getItem('lastPage') || 1) : 1);
"""

SHORTLIST_JS = r"""
function render(page){
  if (!loggedIn()) return loginDialog(() => render(1));
  const pages = Math.ceil(SHORT.length / 20), from = (page - 1) * 20;
  document.getElementById('app').innerHTML = '<aside>Searches (1) · Shortlist ('+SHORT.length+')</aside>'+
    '<div style="height:300px;overflow-y:auto"><table><tbody>'+SHORT.slice(from, from + 20).map(p => row(p)).join('')+'</tbody></table></div>'+
    '<div>'+(from + 1)+'–'+Math.min(SHORT.length, from + 20)+' of '+SHORT.length+
    '<button aria-label="Previous page" '+(page===1?'disabled':'')+'><svg></svg></button>'+
    Array.from({length: pages}, (_, i) => '<button>'+(i+1)+'</button>').join('')+
    '<button aria-label="Next page" id="next" '+(page===pages?'disabled':'')+'><svg></svg></button></div>';
  document.getElementById('next').onclick = () => { fetch('/log?spage' + (page + 1)); setTimeout(render, 150, page + 1); };
}
setTimeout(render, 150, 1);
"""

AGENT_JS = r"""
let shown = 10;
function render(){
  if (!loggedIn()) return loginDialog(render);
  const approved = new URLSearchParams(location.search).get('leadsTab') === 'contacted';
  document.getElementById('app').innerHTML = '<h2>Daily leads</h2><div role="tablist">'+
    '<button role="tab" aria-selected="'+(!approved)+'" id="t1">Leads awaiting approval ('+AWAITING.length+')</button>'+
    '<button role="tab" aria-selected="'+approved+'" id="t2">Profiles approved ('+APPROVED.length+')</button></div>'+
    '<div id="box" style="height:250px;overflow-y:auto"><table><tbody id="rows"></tbody></table><div style="height:40px"></div></div>';
  fill(approved);
  document.getElementById('box').addEventListener('scroll', e => {
    const b = e.target;
    if (approved && b.scrollTop + b.clientHeight >= b.scrollHeight - 30 && shown < APPROVED.length) {
      shown = Math.min(APPROVED.length, shown + 10); setTimeout(fill, 120, true);
    }
  });
  document.getElementById('t2').onclick = () => { history.replaceState(null, '', location.pathname + '?view=sourcing&leadsTab=contacted'); setTimeout(render, 100); };
  document.getElementById('t1').onclick = () => { history.replaceState(null, '', location.pathname + '?view=sourcing'); setTimeout(render, 100); };
}
function fill(approved){
  document.getElementById('rows').innerHTML = (approved ? APPROVED.slice(0, shown) : AWAITING).map(p => row(p, approved ? '' :
      'The candidate is SF-based with about 9 years, at the top of the 7–12 range.')).join('');
}
setTimeout(render, 150);
"""

SHARE_JS = r"""
document.getElementById('app').innerHTML = '<p>PeopleGPT by Juicebox</p><button onclick="fetch(\'/log?edit\')">Edit Search</button>'+
  '<p>This search was built on Juicebox, sign up to view more results and send emails</p>'+PEOPLE.slice(0, 30).map(card).join('');
"""


def page(script, mode="", title="Juicebox"):
    data = {"PEOPLE": PEOPLE, "SHORT": SHORTLIST, "AWAITING": AWAITING, "APPROVED": APPROVED, "MODE": mode}
    consts = "".join(f"const {k} = {json.dumps(v)};\n" for k, v in data.items())
    return (f"<!doctype html><html><head><title>{title}</title></head><body>"
            '<nav><a href="/project/P1/home">Home</a></nav><main id="app"></main>'
            f"<script>{consts}{COMMON}{script}</script></body></html>")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/log":
            LOG.append(u.query)
            self.send_response(204)
            self.end_headers()
            return
        q = parse_qs(u.query)
        if u.path == "/project/P1/search":
            sid = (q.get("search_id") or [""])[0]
            body = page(SEARCH, mode=sid if sid in ("CODE", "EMPTY") else "S1")
        elif u.path.rstrip("/") == "/project/P1/shortlist":
            body = page(SHORTLIST_JS)
        elif u.path.rstrip("/") == "/project/P1/eren":
            body = page(AGENT_JS)
        elif u.path.startswith("/search/"):
            body = page(SHARE_JS, title="PeopleGPT Shared Search")
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())


def start(port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"
