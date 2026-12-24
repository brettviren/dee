import asyncio
import http.client
import json
import logging
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from dee import config, paths
from dee.daemon.procs import Procs
from dee.web import instances, peers
from dee.web.proxy import Proxy

BACKEND = str(Path(__file__).with_name("echo_backend.py"))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def manifest_text(env, port, extra=""):
    return f"""
[hosts.here]
[hosts.there]

[web]
port = {port}
autotunnel = false

[services.echo]
command = ["{sys.executable}", "{BACKEND}", "--socket", "{{socket}}"]
marker = ".proj"

[services.solo]
command = ["{sys.executable}", "{BACKEND}", "--port", "{{port}}"]
listen = "tcp"
singleton = true
rewrite_host = true

[services.ext]
connect = "unix:{env}/ext.sock"

[services.extcmd]
command = ["{sys.executable}", "{BACKEND}", "--socket", "{{socket}}"]
connect = "unix:$XDG_RUNTIME_DIR/extcmd.sock"
{extra}"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A short directory for sockets (Unix socket paths max ~108 bytes): the runtime dir's parent."""
    return paths.runtime_root()


@pytest.fixture
def procs():
    p = Procs()
    yield p
    p.stop_all(grace=2)


@pytest.fixture
def cfg(env, tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(manifest_text(env, free_port()))
    m = config.load(path)
    return m.web.view(m, m.host("here"))


class FakeTunnels:
    """The daemon's tunnels, as the proxy sees them: open_peer runs ``on_open``."""

    def __init__(self):
        self.opened = []
        self.on_open = None

    def open_peer(self, peer, restart=False):
        self.opened.append((peer.name, restart))
        if self.on_open:
            self.on_open()
        else:
            raise RuntimeError("did not come up (fake)")

    def peer_running(self, host):
        return bool(self.opened)


@pytest.fixture
def tunnels():
    return FakeTunnels()


@pytest.fixture
def proxy(cfg, procs, tunnels):
    loop = asyncio.new_event_loop()
    p = Proxy(cfg, procs, tunnels)
    ready = threading.Event()

    def run():
        asyncio.set_event_loop(loop)
        loop.run_until_complete(p.start())
        ready.set()
        loop.run_forever()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert ready.wait(5)
    yield p
    asyncio.run_coroutine_threadsafe(p.close(1.0), loop).result(10)
    loop.call_soon_threadsafe(loop.stop)
    t.join(5)


def get(cfg, host, path="/", method="GET", headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", cfg.port, timeout=10)
    conn.request(method, path, body=body, headers={"Host": f"{host}:{cfg.port}", **(headers or {})})
    r = conn.getresponse()
    data = r.read()
    conn.close()
    return r.status, data


def project(env, name="projx"):
    d = env / name
    (d / ".proj").mkdir(parents=True)
    return d


def test_landing(cfg, proxy):
    st, body = get(cfg, "localhost")
    assert st == 200 and b"dee web on here" in body
    st, body = get(cfg, "localhost", "/status.json")
    data = json.loads(body)
    assert data["host"] == "here"
    assert [h["host"] for h in data["hosts"]] == ["there"]
    assert any(i["service"] == "solo" for i in data["instances"])


def test_rejects_foreign_host(cfg, proxy):
    st, _ = get(cfg, "evil.example.com")
    assert st == 421


def test_up_and_route(cfg, proxy, env, procs):
    d = project(env)
    (d / "sub").mkdir()
    svc = cfg.service("echo")
    found = instances.resolve_dir(svc, str(d / "sub"))  # marker is searched upward
    assert found == d.resolve()
    name = instances.choose_name(cfg, svc, found)
    assert name == "projx"
    inst = instances.Instance("echo", name, str(found))
    instances.save(cfg, inst)
    instances.start(cfg, inst, procs)
    assert instances.is_up(cfg, "echo", "projx")
    st, body = get(cfg, "projx.echo.here.localhost", "/a?b=1", headers={"Connection": "keep-alive"})
    assert st == 200
    req = json.loads(body)
    assert req["target"] == "/a?b=1"
    assert req["headers"]["host"] == f"projx.echo.here.localhost:{cfg.port}"
    assert req["headers"]["connection"] == "close"


def test_autostart_registered(cfg, proxy, env):
    d = project(env, "lazy")
    instances.save(cfg, instances.Instance("echo", "lazy", str(d)))
    assert not instances.is_up(cfg, "echo", "lazy")
    st, body = get(cfg, "lazy.echo.here.localhost")
    assert st == 200
    assert instances.is_up(cfg, "echo", "lazy")


def test_unknown_instance_404(cfg, proxy):
    st, body = get(cfg, "nope.echo.here.localhost")
    assert st == 404 and b"dee start web echo" in body


def test_singleton_tcp_autostart_rewrites_host(cfg, proxy):
    st, body = get(cfg, "solo.here.localhost")
    assert st == 200
    req = json.loads(body)
    port = int(cfg.instance_portfile("solo", "default").read_text())
    assert req["headers"]["host"] == f"127.0.0.1:{port}"
    assert req["headers"]["x-forwarded-host"] == f"solo.here.localhost:{cfg.port}"


def test_origin_checks(cfg, proxy):
    host = f"solo.here.localhost:{cfg.port}"
    st, _ = get(cfg, "solo.here.localhost", method="POST", body=b"x", headers={"Origin": "http://evil.example.com"})
    assert st == 403
    st, _ = get(cfg, "solo.here.localhost", method="POST", body=b"x", headers={"Origin": f"http://other.here.localhost:{cfg.port}"})
    assert st == 403
    st, body = get(cfg, "solo.here.localhost", method="POST", body=b"hi", headers={"Origin": f"http://{host}"})
    assert st == 200 and json.loads(body)["body"] == "hi"
    st, _ = get(cfg, "solo.here.localhost", method="POST", body=b"x", headers={"Sec-Fetch-Site": "cross-site"})
    assert st == 403


def test_upgrade_passthrough(cfg, proxy):
    get(cfg, "solo.here.localhost")  # start it
    with socket.create_connection(("127.0.0.1", cfg.port), timeout=5) as s:
        host = f"solo.here.localhost:{cfg.port}"
        s.sendall(f"GET /ws HTTP/1.1\r\nHost: {host}\r\nOrigin: http://{host}\r\nConnection: Upgrade\r\nUpgrade: test\r\n\r\n".encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            resp += s.recv(4096)
        assert resp.startswith(b"HTTP/1.1 101")
        s.sendall(b"ping")
        assert s.recv(4096) == b"ping"


def test_remote_host_via_socket(cfg, proxy, env):
    sock = cfg.host_socket("there")
    p = subprocess.Popen([sys.executable, BACKEND, "--socket", str(sock)])
    try:
        for _ in range(50):
            if instances.probe(("unix", str(sock))):
                break
            time.sleep(0.1)
        st, body = get(cfg, "x.maggie.there.localhost", "/r")
        assert st == 200
        req = json.loads(body)
        assert req["headers"]["host"] == f"x.maggie.there.localhost:{cfg.port}"
        assert req["target"] == "/r"
    finally:
        p.terminate()
        p.wait()


def test_remote_without_tunnel(cfg, proxy):
    st, body = get(cfg, "x.maggie.there.localhost")
    assert st == 502 and b"dee start tun web.there" in body


def test_unix_front_ignores_host_label(cfg, proxy, env):
    d = project(env, "u")
    inst = instances.Instance("echo", "u", str(d))
    instances.save(cfg, inst)

    class UnixHTTP(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX)
            self.sock.connect(str(cfg.front_socket))

    c = UnixHTTP("x", timeout=10)
    c.request("GET", "/", headers={"Host": "u.echo.whatever-seat-calls-it.localhost:9999"})
    r = c.getresponse()
    assert r.status == 200
    assert json.loads(r.read())["headers"]["host"].startswith("u.echo.whatever")


def test_access_log(env, cfg, proxy, procs, caplog):
    caplog.set_level(logging.INFO, logger="dee")
    logging.getLogger("dee").propagate = True
    d = project(env)
    instances.start(cfg, instances.Instance("echo", "projx", str(d)), procs)
    assert get(cfg, "projx.echo.here.localhost", "/hello?x=1")[0] == 200
    assert get(cfg, "evil.example")[0] == 421
    conn = http.client.HTTPConnection("127.0.0.1", cfg.port, timeout=5)  # a probe: no request, no line
    conn.connect()
    conn.close()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        access = list(dict.fromkeys(r.getMessage() for r in caplog.records if r.name == "dee.web.access"))
        if len(access) >= 2:
            break
        time.sleep(0.05)
    assert len(access) == 2, access
    ok = next(ln for ln in access if " 200 " in ln)  # lines are written as connections close, in any order
    assert "tcp GET http://projx.echo.here.localhost:" in ok
    assert "/hello?x=1 200 " in ok and ok.endswith(" echo/projx")
    bad = next(ln for ln in access if " 421 " in ln)
    assert "evil.example" in bad and "not a dee web name" in bad


def start_backend(path):
    proc = subprocess.Popen([sys.executable, BACKEND, "--socket", str(path)])
    deadline = time.monotonic() + 5
    while not instances.probe(("unix", str(path))):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    return proc


def test_external_service(env, cfg, proxy):
    svc = cfg.services["ext"]
    assert svc.singleton and not svc.managed and svc.listen == "unix"
    st, body = get(cfg, "ext.here.localhost")
    assert st == 502 and b"does not start it" in body
    assert instances.get(cfg, "ext", "default") is None  # nothing registered
    proc = start_backend(env / "ext.sock")
    try:
        st, body = get(cfg, "ext.here.localhost", "/x")
        assert st == 200 and json.loads(body)["target"] == "/x"
        st, body = get(cfg, "localhost", "/status.json")
        ext = next(i for i in json.loads(body)["instances"] if i["service"] == "ext")
        assert ext["up"] and ext["instance"] == "default"
    finally:
        proc.terminate()
        proc.wait()


def test_connect_with_command_autostarts_there(env, cfg, proxy):
    st, body = get(cfg, "extcmd.here.localhost")
    assert st == 200
    assert (env / "extcmd.sock").is_socket()


def test_set_config(env, cfg, proxy, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="dee")
    logging.getLogger("dee").propagate = True
    assert get(cfg, "new.here.localhost")[0] == 404
    path = tmp_path / "config.toml"
    path.write_text(path.read_text() + f'\n[services.new]\nconnect = "unix:{env}/new.sock"\n')
    m = config.load(path)
    proxy.set_config(m.web.view(m, m.host("here")))
    proc = start_backend(env / "new.sock")
    try:
        assert get(cfg, "new.here.localhost")[0] == 200
    finally:
        proc.terminate()
        proc.wait()
    assert any("services +new" in r.getMessage() for r in caplog.records)


def test_singleton_has_one_instance(cfg, proxy):
    st, body = get(cfg, "other.solo.here.localhost")
    assert st == 404 and b"solo.here.localhost" in body
    st, _ = get(cfg, "other.ext.here.localhost")
    assert st == 404


class DeadTunnel:
    """What ssh does when nothing listens at the far end: accept, then drop."""

    def __init__(self, path):
        self.srv = socket.socket(socket.AF_UNIX)
        self.srv.bind(str(path))
        self.srv.listen(16)
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            conn.close()

    def close(self):
        self.srv.shutdown(socket.SHUT_RDWR)
        self.srv.close()


def test_dead_tunnel_gives_502(cfg, proxy):
    dead = DeadTunnel(cfg.host_socket("there"))
    try:
        assert not peers.remote_answers(cfg, "there", timeout=2)
        st, body = get(cfg, "x.maggie.there.localhost")
        assert st == 502 and b"did not answer through the tunnel" in body
        st, body = get(cfg, "localhost")
        assert b"tunnel up, its proxy not answering" in body
    finally:
        dead.close()


def test_dead_tunnel_revived(cfg, proxy, tunnels):
    cfg.hosts["there"].autotunnel = True
    sock = cfg.host_socket("there")
    dead = DeadTunnel(sock)
    revived = []

    def reopen():  # stands in for restarting the link, which starts the far front door first
        dead.close()
        sock.unlink()
        revived.append(start_backend(sock))

    tunnels.on_open = reopen
    tunnels.opened.append(("there", False))  # the daemon keeps a link to there
    try:
        st, body = get(cfg, "x.maggie.there.localhost", "/again")
        assert st == 200 and json.loads(body)["target"] == "/again"
        assert len(revived) == 1 and tunnels.opened[-1] == ("there", True) and peers.remote_answers(cfg, "there")
    finally:
        for p in revived:
            p.terminate()
            p.wait()


def test_autotunnel_opens_peer(cfg, proxy, tunnels):
    cfg.hosts["there"].autotunnel = True
    sock = cfg.host_socket("there")
    started = []
    tunnels.on_open = lambda: started.append(start_backend(sock))
    try:
        st, body = get(cfg, "x.maggie.there.localhost", "/r")
        assert st == 200 and tunnels.opened == [("there", False)]
    finally:
        for p in started:
            p.terminate()
            p.wait()


def test_autotunnel_failure_is_502(cfg, proxy, tunnels):
    cfg.hosts["there"].autotunnel = True
    st, body = get(cfg, "x.maggie.there.localhost")
    assert st == 502 and b"did not come up" in body and b"dee logs tun web.there" in body


def test_post_to_dead_tunnel_not_resent(cfg, proxy, tunnels):
    cfg.hosts["there"].autotunnel = True
    dead = DeadTunnel(cfg.host_socket("there"))
    tunnels.opened.append(("there", False))
    try:
        st, _ = get(cfg, "x.maggie.there.localhost", method="POST", body=b"data",
                    headers={"Origin": f"http://x.maggie.there.localhost:{cfg.port}"})  # fmt: skip
        assert st == 502 and tunnels.opened == [("there", False)]
    finally:
        dead.close()


def test_builtin_files_service(cfg, proxy, env, procs):
    site = env / "site"
    (site / "sub").mkdir(parents=True)
    (site / "index.html").write_text('<a href="sub/page.html">page</a>')
    (site / "sub" / "page.html").write_text('<a href="../index.html">back</a>')
    (site / "sub" / "data.txt").write_text("data\n")
    (env / "secret.txt").write_text("outside\n")
    svc = cfg.service("files")
    assert svc.managed and not svc.marker and not svc.singleton
    name = instances.choose_name(cfg, svc, instances.resolve_dir(svc, str(site)))
    assert name == "site"
    instances.save(cfg, instances.Instance("files", name, str(site)))
    host = "site.files.here.localhost"
    st, body = get(cfg, host)  # started on first visit
    assert st == 200 and b"sub/page.html" in body
    assert get(cfg, host, "/sub/page.html") == (200, b'<a href="../index.html">back</a>')
    st, body = get(cfg, host, "/sub/")  # no index.html: a listing
    assert st == 200 and b"data.txt" in body
    conn = http.client.HTTPConnection("127.0.0.1", cfg.port, timeout=10)
    conn.request("GET", "/sub", headers={"Host": f"{host}:{cfg.port}"})
    r = conn.getresponse()
    assert r.status == 301 and r.getheader("Location") == "/sub/"
    conn.close()
    assert get(cfg, host, "/nope.html")[0] == 404
    assert get(cfg, host, "/../secret.txt")[1] != b"outside\n"
    assert get(cfg, host, "/%2e%2e/secret.txt")[1] != b"outside\n"
    conn = http.client.HTTPConnection("127.0.0.1", cfg.port, timeout=10)
    conn.request("GET", "/sub/data.txt", headers={"Host": f"{host}:{cfg.port}"})
    r = conn.getresponse()
    assert r.read() == b"data\n" and r.getheader("Cache-Control") == "no-cache"
    conn.close()
    sock = cfg.instance_socket("files", "site")
    assert sock.exists()
    instances.stop(cfg, "files", "site", procs)
    assert not instances.is_up(cfg, "files", "site")


def test_builtin_files_overridable(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[hosts.here]\n[web]\n')
    m = config.load(path)
    assert m.web.services["files"].command[1:5] == ["-m", "dee", "run", "files"]
    path.write_text('[hosts.here]\n[[override]]\non = "*"\nservices = ["files"]\ncommand = ["my-server", "{socket}"]\n'
                    f'[instances.www]\non = "here"\nservice = "files"\ndir = "{tmp_path}"\n')  # fmt: skip
    m = config.load(path)
    v = m.web.view(m, m.host("here"))
    assert v.services["files"].command == ["my-server", "{socket}"]
    assert v.declared == {("files", "www"): str(tmp_path)}


@pytest.mark.parametrize("text, msg", [
    ("[web]\nbogus = 1\n", "[web]: unknown keys ['bogus']"),
    ('[web]\non = "nowhere"\n', "nowhere"),
    ("[services.x]\n", "needs a 'command'"),
    ('[services.x]\nconnect = "unix:/x"\nmarker = ".x"\n', "no marker or singleton"),
    ('[services.x]\nconnect = "unix:/x"\nsingleton = false\n', "no marker or singleton"),
    ('[services.x]\ncommand = [1]\n', "command must be"),
    ('[services.x]\ncommand = "x"\nsingleton = true\n[instances.i]\non = "a"\nservice = "x"\ndir = "/"\n',
     "needs no declaring"),
    ('[services.x]\ncommand = "x"\non = "b"\n[instances.i]\non = "a"\nservice = "x"\ndir = "/"\n',
     "x is not offered on a"),
    ('[instances.i]\non = "a"\nservice = "files"\n', "needs dir"),
    ('[instances.i]\non = "a"\nservice = "nope"\ndir = "/"\n', "nope"),
])  # fmt: skip
def test_bad_web_configs(tmp_path, text, msg):
    with pytest.raises(config.ConfigError) as e:
        config.parse("[hosts.a]\n[hosts.b]\n" + text, tmp_path / "c.toml")
    assert msg in str(e.value)


def test_instances_of_several_services(tmp_path):
    m = config.parse('''
[hosts.a]
[hosts.b]
[web]
on = "a"
[services.x]
command = "x --dir '{dir} '"
marker = ".x"
[services.y]
command = ["y"]
[instances.i]
on = "*"
service = "x, y"
dir = "/srv/i/.x"
[[exclude]]
on = "b"
services = ["y"]
[[exclude]]
on = "b"
service = "y"
instances = ["i"]
''', tmp_path / "c.toml")
    a, b = (m.web.view(m, m.host(h)) for h in "ab")
    assert a.enabled and not b.enabled
    assert a.services["x"].command == ["x", "--dir", "{dir} "]
    assert a.declared == {("x", "i"): "/srv/i", ("y", "i"): "/srv/i/.x"} and b.declared == {("x", "i"): "/srv/i"}
    assert "y" not in b.services and b.elsewhere == {"y": ["a"]}
