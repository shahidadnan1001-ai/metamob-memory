"""Background workers for the Transactional Inbox / Outbox.

    python -m app.workers            # inbox consumer + outbox dispatcher in one process

Run as many copies as you like: every claim uses FOR UPDATE SKIP LOCKED, so two workers never
process the same row.
"""
