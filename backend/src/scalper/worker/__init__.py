"""Scheduled maintenance worker package (gap repair, ML outcome scoring, data retention).

Note: The worker runtime NEVER submits or cancels exchange orders; all order execution lives
strictly inside ``scalper.engine``.
"""
