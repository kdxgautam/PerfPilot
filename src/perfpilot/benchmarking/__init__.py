"""Operator-controlled benchmarking. No agent-facing capabilities are exported here."""

from perfpilot.benchmarking.engine import VerificationEngine, establish_baseline, verify_candidate

__all__ = ["VerificationEngine", "establish_baseline", "verify_candidate"]
