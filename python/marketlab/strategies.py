"""Native-bound Python execution baseline. Requires the optional pybind11 module."""
from . import _native as native


class TWAP(native.Strategy):
    """Submit bounded IOC slices on delivered observations, with no hidden book access.

    Cadence is observation-driven: no trading happens until fresh data is delivered.
    quantity counts fills plus outstanding accepted/pending slices, avoiding oversubmission.
    """
    def __init__(self, quantity: int, slice_size: int, interval_ns: int, side=None):
        super().__init__()
        if quantity <= 0 or slice_size <= 0 or interval_ns <= 0:
            raise ValueError("TWAP quantity, slice size and interval must be positive")
        self.quantity, self.slice_size, self.interval = quantity, slice_size, interval_ns
        self.side = side if side is not None else native.Side.BUY

    def on_start(self, now, context):
        self.next_time, self.filled, self.outstanding = now, 0, 0

    def on_market_data(self, now, observation, context):
        if now < self.next_time or observation.mid_price is None or self.outstanding:
            return
        price = observation.best_ask if self.side == native.Side.BUY else observation.best_bid
        amount = min(self.slice_size, self.quantity - self.filled)
        if price is not None and amount > 0:
            self.outstanding = amount
            self.next_time = now + self.interval
            context.submit_order(self.side, native.OrderType.LIMIT, price, amount, native.TimeInForce.IOC)

    def on_execution_report(self, now, report, context):
        if report.type == native.ReportType.TRADE:
            self.filled += report.filled_quantity
            self.outstanding = report.remaining_quantity
        elif report.type in (native.ReportType.REJECTED, native.ReportType.CANCELED):
            self.outstanding = 0
