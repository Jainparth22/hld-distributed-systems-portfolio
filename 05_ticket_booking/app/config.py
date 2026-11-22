"""Settings, read from environment variables when the app is created."""
import os
from dataclasses import dataclass, field


@dataclass
class Settings:
    db_path: str = field(default_factory=lambda: os.getenv("DB_PATH", "bookings.db"))
    webhook_secret: str = field(default_factory=lambda: os.getenv("WEBHOOK_SECRET", ""))
    payment_failure_rate: float = field(
        default_factory=lambda: float(os.getenv("PAYMENT_FAILURE_RATE", "0.2")))
    # A booking untouched for this long is treated as abandoned and recovered.
    recovery_after_seconds: float = field(
        default_factory=lambda: float(os.getenv("RECOVERY_AFTER_SECONDS", "30")))
    sweep_interval_seconds: float = field(
        default_factory=lambda: float(os.getenv("SWEEP_INTERVAL_SECONDS", "5")))
