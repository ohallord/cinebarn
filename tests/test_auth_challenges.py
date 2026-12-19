"""2FA / password-reset codes live in the database so any replica can verify them."""
import asyncio
import hashlib
import time
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import select, update

from media_manager.database import AsyncSessionLocal, async_engine
from media_manager.models import AuthChallenge, AuthChallengeIssue
from media_manager.web.services import auth_challenges as ac

INVALID, WRONG = "invalid session", "wrong code"


def run(coro):
    return asyncio.run(coro)


async def _issue(flow="2fa", user_id="u-1"):
    async with AsyncSessionLocal() as db:  # replica A
        return await ac.issue(db, flow, user_id)


async def _verify(token, code, flow="2fa"):
    async with AsyncSessionLocal() as db:  # replica B: a fresh session, no shared memory
        return await ac.verify(db, flow, token, code, INVALID, WRONG)


async def _row(token):
    async with AsyncSessionLocal() as db:
        return (await db.execute(
            select(AuthChallenge).where(AuthChallenge.id == ac.hash_token(token))
        )).scalar_one_or_none()


class TestAuthChallenges(unittest.TestCase):
    def setUp(self):
        ac._last_purge = float("-inf")
        async def clean():
            async with AsyncSessionLocal() as db:
                from sqlalchemy import delete
                await db.execute(delete(AuthChallenge))
                await db.execute(delete(AuthChallengeIssue))
                await db.commit()
        run(clean())

    def test_code_issued_on_one_session_verifies_on_another(self):
        token, code = run(_issue())
        self.assertEqual(run(_verify(token, code)), "u-1")

    def test_neither_token_nor_code_is_stored_in_plaintext(self):
        token, code = run(_issue())
        row = run(_row(token))
        self.assertIsNotNone(row)
        self.assertNotEqual(row.id, token)
        self.assertEqual(row.id, hashlib.sha256(token.encode()).hexdigest())
        self.assertNotIn(code, row.code_hash)
        self.assertNotIn(token, row.code_hash)

    def test_wrong_code_counts_attempts_across_sessions_then_locks(self):
        token, code = run(_issue())
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(ac.MAX_CODE_ATTEMPTS):
            with self.assertRaises(HTTPException) as cm:
                run(_verify(token, wrong))
            self.assertEqual(cm.exception.detail, WRONG)
        with self.assertRaises(HTTPException) as cm:  # budget spent: even the right code fails,
            run(_verify(token, code))                  # and it looks like any other wrong code
        self.assertEqual(cm.exception.detail, WRONG)
        self.assertEqual(run(_row(token)).attempts, ac.MAX_CODE_ATTEMPTS)

    def test_attempts_persist_between_sessions(self):
        token, code = run(_issue())
        with self.assertRaises(HTTPException):
            run(_verify(token, "000000" if code != "000000" else "111111"))
        self.assertEqual(run(_row(token)).attempts, 1)
        run(_verify(token, code))  # a correct guess does not burn the budget
        self.assertEqual(run(_row(token)).attempts, 1)

    def test_expired_code_is_rejected_and_removed(self):
        token, code = run(_issue())

        async def expire():
            async with AsyncSessionLocal() as db:
                await db.execute(update(AuthChallenge).values(expires_at=datetime.utcnow() - timedelta(seconds=1)))
                await db.commit()
        run(expire())
        with self.assertRaises(HTTPException) as cm:
            run(_verify(token, code))
        self.assertEqual(cm.exception.detail, INVALID)

    def test_ttl_is_ten_minutes(self):
        token, _ = run(_issue())
        row = run(_row(token))
        delta = (row.expires_at - datetime.utcnow()).total_seconds()
        self.assertTrue(ac.CODE_TTL_SECONDS - 5 < delta <= ac.CODE_TTL_SECONDS)
        self.assertEqual(ac.CODE_TTL_SECONDS, 600)

    def test_unknown_token(self):
        with self.assertRaises(HTTPException) as cm:
            run(_verify("nope", "123456"))
        self.assertEqual(cm.exception.detail, INVALID)

    def test_decoy_never_verifies_and_looks_like_a_wrong_code(self):
        token = ac.decoy_token()
        real, _ = run(_issue())
        self.assertEqual(len(token), len(real))  # same shape as a real token
        for _ in range(ac.MAX_CODE_ATTEMPTS + 2):  # never locks, never succeeds
            with self.assertRaises(HTTPException) as cm:
                run(_verify(token, "123456"))
            self.assertEqual(cm.exception.detail, WRONG)
        self.assertIsNone(run(_row(token)))  # nothing was stored

    def test_decoy_expires_like_a_real_token(self):
        old = ac.decoy_token(issued_at=int(time.time()) - ac.CODE_TTL_SECONDS - 1)
        with self.assertRaises(HTTPException) as cm:
            run(_verify(old, "123456"))
        self.assertEqual(cm.exception.detail, INVALID)

    def test_forged_token_is_invalid(self):
        real, _ = run(_issue())
        forged = real[:-1] + ("0" if real[-1] != "0" else "1")
        with self.assertRaises(HTTPException) as cm:
            run(_verify(forged, "123456"))
        self.assertEqual(cm.exception.detail, INVALID)

    def test_unknown_expired_and_decoy_verifies_do_no_writes(self):
        token, code = run(_issue())

        async def expire():
            async with AsyncSessionLocal() as db:
                await db.execute(update(AuthChallenge).values(expires_at=datetime.utcnow() - timedelta(seconds=1)))
                await db.commit()
        run(expire())
        statements, commits = [], []
        from sqlalchemy import event
        eng = async_engine.sync_engine

        def on_exec(conn, cur, statement, *a):
            statements.append(statement)

        def on_commit(conn):
            commits.append(1)
        event.listen(eng, "before_cursor_execute", on_exec)
        event.listen(eng, "commit", on_commit)
        try:
            unknown_but_validly_signed = ac._make_token("r")  # right shape, no row
            for tok in (token, unknown_but_validly_signed, ac.decoy_token(), "garbage"):
                with self.assertRaises(HTTPException):
                    run(_verify(tok, code))
        finally:
            event.remove(eng, "before_cursor_execute", on_exec)
            event.remove(eng, "commit", on_commit)
        writes = [st for st in statements if st.lstrip().upper().startswith(("UPDATE", "DELETE", "INSERT"))]
        self.assertEqual(writes, [])
        self.assertEqual(commits, [])

    def test_purge_runs_at_most_once_a_minute_unless_forced(self):
        async def count():
            async with AsyncSessionLocal() as db:
                return len((await db.execute(select(AuthChallenge))).scalars().all())

        async def expire_all():
            async with AsyncSessionLocal() as db:
                await db.execute(update(AuthChallenge).values(expires_at=datetime.utcnow() - timedelta(seconds=1)))
                await db.commit()
        run(_issue(user_id="a"))  # purges (first call in this process window)
        run(expire_all())
        run(_issue(user_id="b"))  # within a minute: expired row survives
        self.assertEqual(run(count()), 2)

        async def forced():
            async with AsyncSessionLocal() as db:
                await ac.purge_expired(db, force=True)
        run(forced())
        self.assertEqual(run(count()), 1)

    def test_correct_code_uses_constant_time_compare(self):
        token, code = run(_issue())
        with patch.object(ac.hmac, "compare_digest", wraps=ac.hmac.compare_digest) as spy:
            run(_verify(token, code))
            spy.assert_called()
        token, _ = run(_issue(user_id="u-2"))
        with patch.object(ac.hmac, "compare_digest", wraps=ac.hmac.compare_digest) as spy:
            with self.assertRaises(HTTPException):
                run(_verify(token, "000000"))
            spy.assert_called()

    def test_parallel_guesses_share_one_budget_of_five(self):
        token, code = run(_issue())
        wrong = "000000" if code != "000000" else "111111"

        async def storm():
            async def guess():
                async with AsyncSessionLocal() as db:  # each parallel guess on its own session
                    try:
                        await ac.verify(db, "2fa", token, wrong, INVALID, WRONG)
                    except HTTPException as e:
                        return e.detail
            return await asyncio.gather(*(guess() for _ in range(12)))
        results = run(storm())
        self.assertTrue(all(r in (WRONG, INVALID) for r in results), results)
        self.assertEqual(run(_row(token)).attempts, ac.MAX_CODE_ATTEMPTS)  # 12 parallel guesses, 5 spent
        with self.assertRaises(HTTPException):  # and the right code no longer works
            run(_verify(token, code))

    def test_wrong_flow_does_not_verify(self):
        token, code = run(_issue("2fa"))
        with self.assertRaises(HTTPException) as cm:
            run(_verify(token, code, flow="reset"))
        self.assertEqual(cm.exception.detail, INVALID)

    def test_consume_is_one_time_across_sessions(self):
        token, _ = run(_issue())

        async def consume():
            async with AsyncSessionLocal() as db:
                return await ac.consume(db, token)
        self.assertTrue(run(consume()))
        self.assertFalse(run(consume()))

    def test_issue_rate_limit_is_shared_across_sessions(self):
        async def attempt():
            async with AsyncSessionLocal() as db:
                return await ac.issue_allowed(db, "2fa", "u-rl")
        results = [run(attempt()) for _ in range(ac.MAX_CODES_PER_WINDOW + 2)]
        self.assertEqual(results, [True] * ac.MAX_CODES_PER_WINDOW + [False, False])

        async def other():
            async with AsyncSessionLocal() as db:
                return await ac.issue_allowed(db, "reset", "u-rl")
        self.assertTrue(run(other()))  # flows are limited separately

    def test_old_issue_log_entries_age_out(self):
        async def go():
            async with AsyncSessionLocal() as db:
                for _ in range(ac.MAX_CODES_PER_WINDOW):
                    assert await ac.issue_allowed(db, "2fa", "u-age")
                await db.execute(update(AuthChallengeIssue).values(
                    issued_at=datetime.utcnow() - timedelta(seconds=ac.CODE_TTL_SECONDS + 1)))
                await db.commit()
                return await ac.issue_allowed(db, "2fa", "u-age")
        self.assertTrue(run(go()))

    def test_expired_rows_are_pruned_on_issue(self):
        old, _ = run(_issue(user_id="u-old"))

        async def expire():
            async with AsyncSessionLocal() as db:
                await db.execute(update(AuthChallenge).values(expires_at=datetime.utcnow() - timedelta(seconds=1)))
                await db.commit()
        run(expire())
        ac._last_purge = float("-inf")
        run(_issue(user_id="u-new"))
        self.assertIsNone(run(_row(old)))

    def test_code_is_six_digits(self):
        self.assertRegex(ac.new_code(), r"^\d{6}$")


if __name__ == "__main__":
    unittest.main()
