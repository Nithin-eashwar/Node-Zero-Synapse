from app.core.models import Order
from app.util.helpers import validate


class OrderService:
    """Business logic for orders."""

    def place(self, request):
        validate(request)
        order = Order(request)
        return order.save()
