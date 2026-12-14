"""Run on Linux with local Docker Compose, OpenSSL and a prebuilt adapter."""
import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "aios-adapter:1.0.0"
ORIGIN = "https://mock-aios:8443"
FAULTS = {"certificate": "https://wrong-name:8443", "dns": "https://missing-aios.invalid.:8443",
          "refused": "https://127.0.0.1:9"}
# Run in the adapter's network namespace with its actual trust bundle. No SDK credentials.
CLASSIFY = """
import os, socket, ssl, sys
from urllib.parse import urlsplit
target = urlsplit(os.environ['AIOS_HOST'])
context = ssl.create_default_context(cafile='/ca.crt')
try:
    with socket.create_connection((target.hostname, target.port), 3) as conn:
        context.wrap_socket(conn, server_hostname=target.hostname).close()
except (socket.gaierror, ConnectionRefusedError, ssl.SSLCertVerificationError) as exc:
    expected={'dns':socket.gaierror,'refused':ConnectionRefusedError,
              'certificate':ssl.SSLCertVerificationError}
    if isinstance(exc, expected[sys.argv[1]]):
        sys.exit(0)
sys.exit(1)
"""


def run(argv, *, cwd=ROOT, env=None, timeout=75):
    result = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        # Never echo Compose config, logs, request payloads or command arguments.
        if "checks" in argv:
            frames = re.findall(r'File "/checks.py", line (\d+)', result.stderr)
            raise RuntimeError(f"check {argv[-1]} failed at lines {frames}")
        raise RuntimeError(f"{argv[0]} {argv[1]} failed (exit {result.returncode})")
    return result.stdout.strip()


def certificates(folder):
    def openssl(*args):
        run(["openssl", *args], cwd=folder)
    openssl("req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1", "-subj", "/CN=Test CA",
            "-addext", "basicConstraints=critical,CA:TRUE", "-keyout", "ca.key", "-out", "ca.crt")
    openssl("req", "-new", "-nodes", "-newkey", "rsa:2048", "-subj", "/CN=mock-aios",
            "-keyout", "server.key", "-out", "server.csr")
    (folder / "ext").write_text("subjectAltName=DNS:mock-aios\nextendedKeyUsage=serverAuth\n")
    openssl("x509", "-req", "-in", "server.csr", "-CA", "ca.crt", "-CAkey", "ca.key",
            "-CAcreateserial", "-days", "1", "-extfile", "ext", "-out", "server.crt")
    # Only individual files are bind-mounted. Their 0700 parent and CA key stay on the host.
    for name in ("server.key", "ca.crt", "server.crt"):
        (folder / name).chmod(0o444)


def image_id():
    result = run(["docker", "image", "inspect", IMAGE, "--format", "{{.Os}}/{{.Architecture}} {{.Id}}"])
    platform, identity = result.split()
    assert platform == "linux/amd64"
    return identity


def exercise(folder, identity):
    project = "aios-check-" + secrets.token_hex(6)
    keys = {k: secrets.token_hex(32) for k in ("TEST_SDK", "TEST_CLIENT", "TEST_CONTROL")}
    env = {**os.environ, **keys, "TEST_PKI": str(folder), "TEST_ORIGIN": ORIGIN, "TEST_LIMIT": "2"}
    empty = folder / "empty.env"
    empty.touch()
    forbidden = [*keys.values(), "mock-ticket-", "mock-session-", "mock-wrong", "mock-inbound",
                 "mock-private", "mock-material-", "mock-identity", "mock-assistant", "PRIVATE KEY"]
    seen = set()

    print("Project", project, flush=True)

    def compose(*args):
        return run(["docker", "compose", "-p", project, "--env-file", str(empty),
                    "-f", "compose.mock.yaml", *args], env=env)

    def start(*services, flags=()):
        compose("up", "-d", "--wait", "--wait-timeout", "35", "--no-deps", *flags, *services)

    def generation(service):
        cid = compose("ps", "-q", service)
        info = run(["docker", "inspect", "--format",
                    "{{.Image}} {{.State.StartedAt}} {{json .HostConfig.PortBindings}}", cid])
        image, started, bindings = info.split(" ", 2)
        assert not json.loads(bindings)
        if service == "adapter":
            assert image == identity
        return cid, started

    def check(case):
        print("RUN", case, flush=True)
        output = compose("run", "--rm", "--no-deps", "-T", "checks", case)
        logs = compose("logs", "--no-color", "adapter")
        peer_logs = compose("logs", "--no-color", "mock-aios")
        if any(s in logs or s in peer_logs or s in output for s in forbidden):
            raise AssertionError("sensitive marker present")
        assert "Traceback" not in logs and "intentional test stream interruption" not in logs
        if case == "matrix":
            assert "intentional test stream interruption" in peer_logs
        lines = output.splitlines()
        assert lines[-1].startswith("TRACE ")
        trace = json.loads(lines[-1][6:])
        assert len(trace["requests"]) >= 3 and re.fullmatch("[0-9a-f]{16}", trace["boot"])
        for rid, status, code in trace["requests"]:
            assert re.fullmatch("[0-9a-f]{32}", rid) and rid not in seen
            seen.add(rid)
            assert logs.count(f"id={rid} status={status} code={code}") == 1
        for line in lines[:-1]:
            assert re.fullmatch(r"PASS [a-z0-9-]+ expected=\([\d, ]+\) actual=\([\d, ]+\) status=\d{3}", line)
            print(line)
        print("PASS", case, "matched request logs", len(trace["requests"]) - 2, "plus 2 probes", flush=True)
        return trace["boot"]

    try:
        config = json.loads(compose("--profile", "test", "config", "--format", "json"))
        assert set(config["services"]) == {"adapter", "mock-aios", "checks"}
        assert config["networks"]["isolated"]["internal"] is True
        for service in config["services"].values():
            assert not service.get("ports") and set(service["networks"]) == {"isolated"}
            assert service["read_only"]
        start("mock-aios", "adapter", flags=("--build",))
        for service in ("mock-aios", "adapter"):
            generation(service)
        boot = check("matrix")
        original = generation("adapter")
        compose("restart", "mock-aios")
        start("mock-aios", flags=("--no-recreate",))
        assert generation("adapter") == original
        new_boot = check("restart-mock")
        assert new_boot != boot
        peer = generation("mock-aios")
        env["TEST_LIMIT"] = "1"
        for case in ("limit", *FAULTS, "recover"):
            env["TEST_ORIGIN"] = FAULTS.get(case, ORIGIN)
            print("Recreating adapter for", case, flush=True)
            start("adapter", flags=("--force-recreate",))
            current = generation("adapter")
            assert current != original and generation("mock-aios") == peer
            original = current
            if case in FAULTS:
                compose("exec", "-T", "adapter", "python", "-c", CLASSIFY, case)
            assert check(case) == new_boot
        print("PASS matched", len(seen), "unique request IDs including probes")
        return {boot, new_boot}
    finally:
        failed = sys.exc_info()[0] is not None
        problems = []
        try:
            compose("down", "--volumes", "--rmi", "local", "--remove-orphans", "--timeout", "3")
        except Exception:
            problems.append("down")
        for what in ("container", "network", "volume", "image"):
            try:
                assert not run(["docker", what, "ls", "-q", *(["-a"] if what == "container" else []),
                                "--filter", "label=com.docker.compose.project=" + project])
            except Exception:
                problems.append(what)
        try:
            assert image_id() == identity
        except Exception:
            problems.append("base-image")
        if problems:
            print("FAIL cleanup or image check", project, *problems, file=sys.stderr)
            if not failed:
                raise RuntimeError("cleanup failed")
        else:
            print("PASS cleanup: containers networks volumes images")


def main():
    if not __debug__:
        raise RuntimeError("assertions must be enabled")
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=1, choices=(1, 2))
    parser.add_argument("--expected-id", help="optional trusted local image ID including sha256:")
    args = parser.parse_args()
    identity = image_id()
    if args.expected_id and identity != args.expected_id:
        raise RuntimeError("unexpected adapter image ID")
    run(["docker", "run", "--rm", "--network", "none", "--read-only",
         "-v", f"{ROOT}/mock_aios/server.py:/peer/server.py:ro",
         "-v", f"{ROOT}/tests/mock_contract.py:/peer/check.py:ro", identity, "python", "/peer/check.py"])
    print("PASS isolated mock credential and session checks")
    boots = set()
    for i in range(args.rounds):
        print("Round", i + 1, identity)
        with tempfile.TemporaryDirectory(prefix="aios-mock-") as tmp:
            folder = Path(tmp)
            certificates(folder)
            current = exercise(folder, identity)
            assert boots.isdisjoint(current)
            boots.update(current)
        assert not folder.exists()
        print("PASS temporary stack and certificates removed, production image unchanged", identity)


if __name__ == "__main__":
    main()
