"""HTTP-facing entry points for the sample shop."""
from app.core.service import OrderService


def handle_order(request):
    """Place an order from an incoming request."""
    service = OrderService()
    return service.place(request)


def health():
    return {"ok": True}
