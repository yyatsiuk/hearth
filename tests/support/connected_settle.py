"""Synthetic content, independent background traffic and layout-only motion."""

import json
from urllib.parse import parse_qs

DESCRIPTION = "The fixture lamp has a linen shade, a brass base and a replaceable bulb."
LATE = "The late specification gives the lamp a three year warranty."
RESULT = "The stock search found the lamp in two of three warehouses."
# The measured page (2026-11-25): its data request starts at 1.5 s, the answer arrives at
# 3.7 s and a timer shows it at 4.3 s; an image holds the load event until 2.7 s. A session
# check stands for whatever the page loads before it asks for the data.
ASSETS = {
    "/settle-session": (1.5, "application/json", b"{}"),
    "/results": (2.2, "application/json", json.dumps({"result": RESULT}).encode()),
    "/settle-pixel": (2.7, "image/gif", b""),
}


def page(query: str) -> bytes:
    options = parse_qs(query)
    flags = {
        "hang",
        "beacon",
        "carousel",
        "late",
        "grow",
        "data",
        "fetch",
        "chain",
        "poll",
    }.intersection(options.get("activity", [""])[0].split(","))
    count = min(20_000, int(options.get("nodes", ["0"])[0])) // 2
    paragraphs = "".join(f"<p>Fixture detail {i}.</p>" for i in range(count))
    return f"""<!doctype html><title>Fixture lamp</title><main><h1>Fixture lamp</h1>
<p id="description">{"" if "late" in flags else DESCRIPTION}</p><p id="updates"></p>
{paragraphs}</main><aside id="carousel"></aside><script>
const flags = new Set({sorted(flags)!r});
document.addEventListener('DOMContentLoaded', () => {{
  const root = document.documentElement.dataset;
  const mark = () => root.stable = Date.now();
  mark();
  if (flags.has('hang')) {{
    const image = new Image(); image.src = '/hang'; document.body.append(image);
  }}
  if (flags.has('beacon')) setInterval(() => navigator.sendBeacon('/pulse'), 300);
  if (flags.has('carousel')) setInterval(() => {{
    const el = document.querySelector('#carousel');
    el.style.width = el.offsetWidth === 120 ? '125px' : '120px';
    void el.offsetWidth;
  }}, 400);
  if (flags.has('fetch')) void fetch('/hang');
  if (flags.has('poll')) void fetch('/hang', {{headers: {{Accept: 'application/json'}}}});
  if (flags.has('data')) fetch('/specs', {{headers: {{Accept: 'text/plain'}}}})
    .then(r => r.text()).then(text => {{
      document.querySelector('#updates').textContent = text; mark();
    }});
  if (flags.has('chain')) {{
    const json = url => fetch(url, {{headers: {{Accept: 'application/json'}}}}).then(r => r.json());
    json('/settle-session').then(() => json('/results?token=QUERY_MUST_NOT_LEAK'))
      .then(data => setTimeout(() => {{
        document.querySelector('#updates').textContent = data.result; mark();
      }}, 600));
    const pixel = new Image(); pixel.src = '/settle-pixel'; document.body.append(pixel);
  }}
  if (flags.has('late')) setTimeout(() => {{
    document.querySelector('#description').textContent = '{DESCRIPTION} {LATE}'; mark();
  }}, 1500);
  if (flags.has('grow')) {{
    const text = document.querySelector('#updates').appendChild(document.createTextNode(''));
    let n = 0;
    const timer = setInterval(() => {{
      text.appendData(' Detail number ' + ++n + '.'); mark();
      if (n === 10) clearInterval(timer);
    }}, 300);
  }}
}});
</script>""".encode()
