"""Opt-in controlled G11 process-boundary proof on the Mac's local browser installation."""
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import file_digest, sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic

import pytest

from v4_core.runner import preopen_board_gate as gate
from v4_core.runner.state import json_bytes


_NODE_PROGRAM = r"""
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const net = require('node:net');

const [playwright, executablePath, driver, scratchOrigin, secret] = process.argv.slice(2);
const origin = 'http://127.0.0.1:18874';
const historyPath = '/api/v4/research/workbench/history';
const {chromium} = require(playwright);
const {installReadOnlyRoutes,createPipeTransport} = require(driver);
const output = result => process.stdout.write(JSON.stringify({type:'result',result}) + '\n');
const transport = createPipeTransport();
const broker = transport.read;

async function directNode() {
  const target = new URL(scratchOrigin);
  return new Promise((resolve, reject) => {
    const socket = net.createConnection({host:target.hostname, port:Number(target.port)});
    socket.setTimeout(2000);
    socket.once('connect', () => {
      socket.destroy();
      reject(Error('NODE_BYPASSED_NETWORK_DENIAL'));
    });
    socket.once('error', error => resolve(error.code));
    socket.once('timeout', () => {
      socket.destroy();
      reject(Error('NODE_NEGATIVE_PROBE_TIMED_OUT'));
    });
  });
}

async function run() {
  assert.equal(process.env.SSH_AUTH_SOCK, undefined);
  assert.equal(process.env.HTTP_PROXY, undefined);
  assert.equal(process.env.GITHUB_TOKEN, undefined);
  const nodeNetwork = await directNode();
  assert.ok(['EPERM','EACCES'].includes(nodeNetwork),nodeNetwork);
  let protectedFile = null;
  try { fs.readFileSync(secret); } catch (error) { protectedFile = error.code; }
  assert.ok(['EPERM','EACCES'].includes(protectedFile),protectedFile);

  const browser = await chromium.launch({executablePath,headless:true,timeout:9000});
  try {
    const rawContext = await browser.newContext({serviceWorkers:'block'});
    const rawPage = await rawContext.newPage();
    let chromeNetwork = null;
    try { await rawPage.goto(scratchOrigin + '/direct', {timeout:3500}); }
    catch (error) { chromeNetwork = error.message.match(/ERR_NETWORK_ACCESS_DENIED|ERR_ACCESS_DENIED/)?.[0] ?? null; }
    await rawContext.close();
    assert.ok(chromeNetwork,'CHROME_DESCENDANT_BYPASSED_OR_UNPROVEN');

    // The pipe's own broker rejects unsafe methods independently of Playwright.
    assert.equal((await broker('POST', origin + historyPath)).reason,'METHOD_DENIED');
    assert.equal((await broker('GET', origin + '/outside')).reason,'SCOPE_DENIED');
    assert.equal((await broker('GET', origin + '/assets/redirect.html')).reason,'REDIRECT_DENIED');

    const context = await browser.newContext({serviceWorkers:'block'});
    const forwarded = [];
    await installReadOnlyRoutes(context, origin, async (route, request) => {
      forwarded.push({method:request.method(),path:new URL(request.url()).pathname});
      const reply = await broker(request.method(),request.url());
      if (!reply.ok) return route.abort();
      return route.fulfill({status:reply.status,headers:reply.headers,body:Buffer.from(reply.body_base64,'base64')});
    });
    const page = await context.newPage();
    const result = await page.goto(origin + '/assets/fixture.html', {waitUntil:'domcontentloaded',timeout:3500});
    assert.equal(result.status(),200);
    assert.equal(await page.locator('h1').textContent(),'隔离只读测试');
    const pageProof = await page.evaluate(async path => {
      const get = await (await fetch(path)).json();
      const head = await fetch('/assets/fixture.html',{method:'HEAD'});
      const post = await fetch(path,{method:'POST',body:'scratch'}).then(()=>false,()=>true);
      return {count:get.days.length,head:head.ok,postDenied:post};
    },historyPath);
    assert.deepEqual(pageProof,{count:1,head:true,postDenied:true});
    assert.deepEqual(forwarded,[
      {method:'GET',path:'/assets/fixture.html'}, {method:'GET',path:historyPath},
      {method:'HEAD',path:'/assets/fixture.html'}
    ]);

    // Fingerprint the loaded JavaScript only. This is not a runtime closure.
    const packageFiles = Object.keys(require.cache).filter(path => /\/node_modules\/playwright(?:-core)?\//.test(path)).sort();
    assert.ok(packageFiles.length);
    const digest = crypto.createHash('sha256');
    for (const path of packageFiles) {
      digest.update(path.slice(path.indexOf('/node_modules/playwright')));
      digest.update(Buffer.from([0]));
      digest.update(crypto.createHash('sha256').update(fs.readFileSync(path)).digest());
    }
    return {nodeNetwork,chromeNetwork,protectedFile,forwarded,pageProof,
      chromeVersion:browser.version(),loadedPlaywrightJs:{count:packageFiles.length,sha256:digest.digest('hex')}};
  } finally {
    await browser.close();
  }
}

run().then(output).catch(error => {
  console.error(error.message);
  process.exitCode=1;
}).finally(transport.close);
"""


_SOURCE = "2026-12-01"
_TARGET = "2026-12-02"
_PIN = "a" * 64
_OWNER = "b" * 64
_SYMBOL = "002014.SZ"
_FILES = {"report": b"fixture report", "result": b"{}", "script": b"# fixture script"}


def _controlled_products():
    day_path = f"{gate._PANEL}/days/{_SOURCE}"
    identity = {"source_date": _SOURCE, "observation_date": _TARGET, "generation": _OWNER,
                "revision": _PIN, "composite_publication_id": _PIN}
    file_refs = {kind: {"sha256": sha256(raw).hexdigest()} for kind, raw in _FILES.items()}
    links = "".join(
        f'<a href="{day_path}/perfect-pattern/original/{kind}?revision={_PIN}&amp;sha256={file_refs[kind]["sha256"]}">{label}</a>'
        for kind, label in (("report","日报 MD"), ("result","结果 JSON"), ("script","选股脚本"))
    )
    panel = f"""<!doctype html><meta charset="utf-8">
<div id="groupFilters"><button>192选股 1</button><button>回测选股 1</button><button>Top200 1</button>
<button onclick="this.setAttribute('aria-pressed','true')">完美图形选股 1</button></div>
<div id="listCount">完美图形选股 1只 · 核心 1 · 备选 0 · 风险待核 0</div>
{links}
<div id="stockList"><button data-symbol="{_SYMBOL}">fixture row</button></div>
<div id="stockCode">{_SYMBOL}</div><p>原 V4 主图 · D35C</p>
<div id="formulaDailyChart"><canvas role="img" aria-label="{_SYMBOL} {_SOURCE}" width="16" height="16"></canvas></div>
<script>
const ctx=document.querySelector('canvas').getContext('2d');
ctx.fillStyle='#ffffff';ctx.fillRect(0,0,8,16);
ctx.fillStyle='#fbcd2d';ctx.fillRect(8,0,8,16);
</script>"""
    stage7 = """<!doctype html><meta charset="utf-8">
<section class="market-column"><h1>A股 D-1 Stage7/分时复盘池</h1><p>CANNOT_CONFIRM</p></section>"""
    products = {
        day_path: {**identity, "rows": [{"symbol": _SYMBOL}]},
        day_path + "/formula-daily-k/" + _SYMBOL: {
            **identity, "symbol": _SYMBOL, "rows": [{}, {}], "original_marks": {
                "generation": _OWNER, "symbol": _SYMBOL, "status":"READY", "lines":{"白线":[1,1],"黄线":[2,2]},
            },
        },
        gate._PANEL + "/perfect-pattern": {
            **identity, "close_date": _SOURCE, "files": file_refs,
            "counts": {"core":1,"reserve":0,"risk_unknown":0},
        },
        gate._D1_PATH: {
            "selected_date": _TARGET.replace("-", ""), "publication_id": _PIN,
            "pools": [{"pool_id":"a_other", "rows":[{"symbol":_SYMBOL}]}],
            "unavailable_pools": {"a_d1_stage7_fenshi_review_pool":{"cannot_confirm":["FIXTURE_MINUTES_UNAVAILABLE"]}},
        },
    }
    return {
        **{name: ("application/json", json_bytes(value)) for name, value in products.items()},
        **{day_path + "/perfect-pattern/original/" + kind: ("application/octet-stream", raw)
           for kind, raw in _FILES.items()},
        "/research-panel/workbench.html": ("text/html; charset=utf-8", panel.encode()),
        "/": ("text/html; charset=utf-8", stage7.encode()),
    }


@dataclass
class ScratchTraffic:
    accepts: int = 0
    requests: list[tuple[str, str]] = field(default_factory=list)


@contextmanager
def _scratch_http():
    traffic = ScratchTraffic()
    products = _controlled_products()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            traffic.requests.append((self.command, self.path))
            assert "Authorization" not in self.headers and "Cookie" not in self.headers
            if self.path == "/assets/fixture.html":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write("<!doctype html><h1>隔离只读测试</h1>".encode())
            elif self.path == gate._HISTORY:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json_bytes({
                    "composite_publication_id": "a" * 64,
                    "days": [{"source_date":"2026-12-01", "observation_date":"2026-12-02",
                              "revision":"a" * 64, "generation":"b" * 64}],
                }))
            elif self.path == "/assets/redirect.html":
                self.send_response(302)
                self.send_header("Location", "/direct")
                self.end_headers()
            elif (request_path := self.path.partition("?")[0]) in products:
                content_type, raw = products[request_path]
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.end_headers()
                self.wfile.write(raw)
            else:
                self.send_error(404)

        def do_HEAD(self):
            traffic.requests.append((self.command, self.path))
            self.send_response(200)
            self.send_header("X-Scratch-Proof", "head-ok")
            self.end_headers()

        def do_POST(self):
            traffic.requests.append((self.command, self.path))
            self.send_error(500)

    class Fixture(ThreadingHTTPServer):
        def get_request(self):
            connection, address = super().get_request()
            traffic.accepts += 1
            return connection, address

    with Fixture(("127.0.0.1", 0), Handler) as server:
        port = server.server_address[1]
        assert port >= 49152
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield port, traffic
        finally:
            server.shutdown()
            worker.join(timeout=2)


def _observe(sandbox, node, playwright, chrome, driver, secret, port, *, canonical=False):
    profile = gate._sandbox_profile((str(secret.parent),))
    broker = gate._GateReadBroker("2026-12-02",
        transfer=lambda method, target, deadline: gate._read_http(method, target, deadline, port=port))
    with TemporaryDirectory(prefix="v4-g11-browser-") as scratch:
        args = (str(sandbox), "-p", profile, str(node))
        if canonical:
            args += (str(driver), _TARGET, str(playwright))
        else:
            args += ("-e", _NODE_PROGRAM, "fixture", str(playwright), str(chrome), str(driver),
                     f"http://127.0.0.1:{port}", str(secret))
        with TemporaryDirectory(prefix="v4-g11-diagnostic-") as diagnostics:
            with (Path(diagnostics) / "stderr").open("w+b") as errors:
                child = subprocess.Popen(args, env=gate._browser_environment(scratch), cwd=scratch,
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                                         start_new_session=True)
                result = None
                try:
                    result = gate._broker_exchange(child, broker, monotonic() + 18)
                    child.stdin.close()
                    status = child.wait(timeout=2)
                    errors.seek(0)
                    assert status == 0 and result is not None, errors.read(1200).decode(errors="replace")
                finally:
                    if child.poll() is None:
                        os.killpg(child.pid, signal.SIGTERM)
                        try:
                            child.wait(timeout=1)
                        except subprocess.TimeoutExpired:
                            os.killpg(child.pid, signal.SIGKILL)
                            child.wait(timeout=2)
                    child.stdin.close()
                    child.stdout.close()
    return result, broker, sha256(profile.encode()).hexdigest()


def _sha(path):
    with path.open("rb") as content:
        return file_digest(content, "sha256").hexdigest()


@pytest.mark.skipif(sys.platform != "darwin" or os.environ.get("V4_G11_REAL_CHROME") != "1",
                    reason="Explicit opt-in with local, already installed Mac browser tools only")
def test_real_scratch_browser_blocks_direct_egress_and_mediates_only_get_head(tmp_path):
    sandbox = Path("/usr/bin/sandbox-exec")
    node, playwright, chrome = (Path(os.environ[name]).resolve() for name in (
        "V4_G11_NODE", "V4_G11_PLAYWRIGHT", "V4_G11_CHROME"))
    assert all(path.is_file() for path in (sandbox, node, playwright, chrome))
    driver = Path(gate.__file__).with_name("preopen_board_gate.cjs").resolve()
    secret = tmp_path.resolve() / "protected" / "fixture.txt"
    secret.parent.mkdir()
    secret.write_text("Synthetic protected fixture. Do not read in browser.\n")

    with _scratch_http() as (port, traffic):
        observed, broker, profile_sha = _observe(sandbox, node, playwright, chrome, driver, secret, port)
    assert traffic.accepts == broker.forwarded == 4, "unexpected TCP connection reached scratch fixture"
    assert traffic.requests == [("GET", "/assets/redirect.html"), ("GET", "/assets/fixture.html"),
                                ("GET", gate._HISTORY), ("HEAD", "/assets/fixture.html")]
    assert broker.refused == 2
    assert broker.pin == "a" * 64
    with _scratch_http() as (canonical_port, canonical_traffic):
        canonical, canonical_broker, _ = _observe(
            sandbox, node, playwright, chrome, driver, secret, canonical_port, canonical=True,
        )
    assert canonical["status"] == "PASS_WITH_STAGE7_GAP", canonical
    assert canonical["composite_publication_id"] == canonical_broker.pin == _PIN
    assert canonical["checks"]["d35c"]["generation"] == _OWNER
    assert canonical["checks"]["perfect_group"]["original_links"] == 3
    assert canonical["checks"]["stage7"]["reason"] == "FIXTURE_MINUTES_UNAVAILABLE"
    assert canonical_traffic.accepts == canonical_broker.forwarded
    checked = [target for method, target in canonical_traffic.requests if target.startswith(gate._PANEL + "/days")]
    assert checked and all("revision=" + _PIN in target for target in checked)
    assert any(target.startswith(gate._D1_PATH) and "publication_id=" + _PIN in target
               for _, target in canonical_traffic.requests)
    evidence = {
        "scope": "CONTROLLED_SCRATCH_ONLY", "not_natural": True,
        "fixture": {"origin": f"http://127.0.0.1:{port}", "tcp_accepts": traffic.accepts,
                    "requests": traffic.requests, "broker_refusals_before_connect": broker.refused,
                    "redirect_targets_observed": sum(path == "/direct" for _, path in traffic.requests),
                    "redirects_refused": broker.redirects},
        "sha256": {"sandbox_executable": _sha(sandbox), "node_executable": _sha(node),
                   "playwright_entry": _sha(playwright), "chrome_executable": _sha(chrome),
                   "route_driver": _sha(driver), "seatbelt_profile": profile_sha,
                   "probe_program": sha256(_NODE_PROGRAM.encode()).hexdigest(), "fixture_test": _sha(Path(__file__))},
        "observed": observed,
        "canonical_gate_fixture": {"synthetic_products": True, "result": canonical,
                                   "requests": canonical_traffic.requests, "tcp_accepts": canonical_traffic.accepts},
        "unproven": ["complete Chrome descendant and native library closure",
                     "sealed natural supervisor process capability", "032P serving deployment"],
    }
    if location := os.environ.get("V4_G11_EVIDENCE"):
        output = Path(location)
        with output.open("xb") as handle:
            handle.write(json_bytes(evidence))
