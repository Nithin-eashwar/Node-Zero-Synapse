class Order:
    def __init__(self, data):
        self.data = data

    def save(self):
        return persist(self)


def persist(obj):
    """Pretend to write to a database."""
    return id(obj)
