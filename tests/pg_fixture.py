"""Throwaway local Postgres for integration tests. Skips cleanly when no binaries exist."""
import os
import shutil
import socket
import subprocess
import tempfile


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _pg_bin():
    for d in ("", "/opt/homebrew/opt/postgresql@16/bin/", "/usr/lib/postgresql/16/bin/"):
        initdb = (d + "initdb") if d else shutil.which("initdb")
        if initdb and os.path.exists(initdb):
            return os.path.dirname(initdb)
    found = shutil.which("initdb")
    return os.path.dirname(found) if found else None


REQUIRE_ENV = "MM_REQUIRE_PG_TESTS"


def requires_postgres(cls):
    """Skip the class when no local Postgres binaries exist, unless MM_REQUIRE_PG_TESTS=1,
    in which case their absence is a failure (set it in CI so these never skip silently)."""
    import unittest
    if _pg_bin():
        return cls
    if os.getenv(REQUIRE_ENV, "").strip().lower() in ("1", "true", "yes"):
        @classmethod
        def setUpClass(klass):
            raise AssertionError(f"{REQUIRE_ENV} is set but no Postgres binaries (initdb) were found")
        cls.setUpClass = setUpClass
        return cls
    return unittest.skip("no local Postgres binaries (initdb) - integration test skipped")(cls)


class LocalPostgres:
    """initdb + pg_ctl in a temp dir, TCP on 127.0.0.1 only, trust auth, removed on stop()."""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="mm_pg_")
        self.env = dict(os.environ, LC_ALL="en_US.UTF-8")  # macOS postmaster needs a valid locale
        self.port = _free_port()
        self.bin = _pg_bin()
        self.data = os.path.join(self.dir, "data")
        subprocess.run([os.path.join(self.bin, "initdb"), "-D", self.data, "-A", "trust", "-U", "mm"],
                       check=True, capture_output=True, env=self.env)
        subprocess.run([os.path.join(self.bin, "pg_ctl"), "-D", self.data, "-w", "-l", os.path.join(self.dir, "log"),
                        "-o", f"-p {self.port} -c listen_addresses=127.0.0.1 -c unix_socket_directories=''", "start"],
                       check=True, capture_output=True, env=self.env)
        self.uri = f"postgresql+asyncpg://mm@127.0.0.1:{self.port}/postgres"
        self.sync_uri = f"postgresql+psycopg2://mm@127.0.0.1:{self.port}/postgres"

    def stop(self):
        subprocess.run([os.path.join(self.bin, "pg_ctl"), "-D", self.data, "-m", "immediate", "stop"],
                       capture_output=True, env=self.env)
        shutil.rmtree(self.dir, ignore_errors=True)
