"""Spending limits, approval gates, and job transitions.

Paid work cannot start twice, and a submit whose result is unknown is never
retried automatically. Callers poll or reconcile those jobs instead.
"""

import sqlite3
from datetime import UTC, datetime

from app.errors import (
    ApprovalRequired,
    DoubleSubmit,
    OverBudget,
    UncertainBlocked,
    UnknownPricing,
)
from app.money import money, money_str

ACTIVE = ("submitting", "pending", "in_progress")
HELD = ACTIVE + ("uncertain",)
SPENT = ("completed", "failed", "reconciled_billed")


def now() -> str:
    return datetime.now(UTC).isoformat()


def budget_snapshot(connection: sqlite3.Connection, project_id: str) -> dict:
    project = connection.execute(
        "SELECT budget_limit_usd FROM projects WHERE id = ?", (project_id,)
    ).fetchone()
    if project is None:
        raise KeyError(project_id)
    spent = _sum(
        connection,
        """
        SELECT actual_cost_usd FROM jobs
        WHERE project_id = ? AND status IN ('completed', 'failed', 'reconciled_billed')
          AND actual_cost_usd IS NOT NULL
        """,
        project_id,
    )
    pending = _sum(
        connection,
        """
        SELECT quote_usd FROM jobs
        WHERE project_id = ? AND status IN ('submitting', 'pending', 'in_progress', 'uncertain')
        """,
        project_id,
    )
    reserved = _sum(
        connection,
        """
        SELECT remaining_usd FROM quotes
        WHERE project_id = ? AND status = 'approved'
        """,
        project_id,
    )
    limit = money(project["budget_limit_usd"])
    remaining = money(limit - spent - pending - reserved)
    return {
        "limit": money_str(limit),
        "spent": money_str(spent),
        "pending": money_str(pending),
        "reserved": money_str(reserved),
        "remaining": money_str(remaining),
    }


def assert_quote_fits(connection: sqlite3.Connection, project_id: str, amount) -> None:
    if amount is None:
        raise UnknownPricing("Current pricing for this request is not published, so nothing was submitted.")
    snapshot = budget_snapshot(connection, project_id)
    needed = money(amount)
    if needed > money(snapshot["remaining"]):
        raise OverBudget(
            "This quote of "
            f"${money_str(needed)} is above the ${snapshot['remaining']} still available "
            f"after spent, in-flight, and already approved quotes."
        )


def assert_job_fits(connection: sqlite3.Connection, project_id: str, amount) -> None:
    """The approved quote is already reserved, so it is not counted twice."""
    snapshot = budget_snapshot(connection, project_id)
    committed = money(snapshot["spent"]) + money(snapshot["pending"]) + money(amount)
    if committed > money(snapshot["limit"]):
        raise OverBudget("Starting this job would put spent and in-flight charges above the project limit.")


def assert_can_submit(
    connection: sqlite3.Connection, project_id: str, kind: str, section_id: str | None
) -> None:
    uncertain = connection.execute(
        "SELECT id FROM jobs WHERE project_id = ? AND status = 'uncertain' LIMIT 1",
        (project_id,),
    ).fetchone()
    if uncertain is not None:
        raise UncertainBlocked(
            "A previous submission may have been billed, but its result is unknown. "
            f"Reconcile job {uncertain['id']} from your OpenRouter activity before spending more. "
            "It will not be submitted again automatically."
        )
    if section_id is None:
        active = connection.execute(
            """
            SELECT id FROM jobs
            WHERE project_id = ? AND kind = ? AND section_id IS NULL
              AND status IN ('submitting', 'pending', 'in_progress')
            LIMIT 1
            """,
            (project_id, kind),
        ).fetchone()
    else:
        active = connection.execute(
            """
            SELECT id FROM jobs
            WHERE project_id = ? AND kind = ? AND section_id = ?
              AND status IN ('submitting', 'pending', 'in_progress')
            LIMIT 1
            """,
            (project_id, kind, section_id),
        ).fetchone()
    if active is not None:
        raise DoubleSubmit(
            f"Job {active['id']} is already in progress for this step. It was not submitted again."
        )


def require_approved_quote(connection: sqlite3.Connection, project_id: str, quote_id: str) -> sqlite3.Row:
    quote = connection.execute(
        "SELECT * FROM quotes WHERE id = ? AND project_id = ?",
        (quote_id, project_id),
    ).fetchone()
    if quote is None or quote["status"] != "approved":
        raise ApprovalRequired("Approve the current quote before anything is sent for generation.")
    return quote


def _sum(connection: sqlite3.Connection, query: str, project_id: str):
    total = money(0)
    for row in connection.execute(query, (project_id,)):
        total += money(row[0])
    return money(total)


def restart_disposition(connection: sqlite3.Connection) -> dict[str, list[str]]:
    """Mark unfinished submits with no provider id as uncertain. Never resubmit them."""
    uncertain: list[str] = []
    poll: list[str] = []
    rows = connection.execute(
        """
        SELECT * FROM jobs
        WHERE status IN ('submitting', 'pending', 'in_progress')
        """
    ).fetchall()
    for row in rows:
        if not row["external_job_id"]:
            connection.execute(
                """
                UPDATE jobs
                SET status = 'uncertain',
                    error = 'Restarted before saving provider id. Check billing. Not resubmitted.',
                    updated_at = ?
                WHERE id = ?
                """,
                (now(), row["id"]),
            )
            if row["batch_id"]:
                connection.execute(
                    "UPDATE batch_runs SET status='stopped', error='Check provider activity before continuing.' WHERE id=?",
                    (row["batch_id"],),
                )
            connection.execute(
                "UPDATE quotes SET status='consumed', remaining_usd='0' WHERE id=?", (row["quote_id"],)
            )
            uncertain.append(row["id"])
        else:
            poll.append(row["id"])
    connection.commit()
    return {"uncertain": uncertain, "poll": poll}
