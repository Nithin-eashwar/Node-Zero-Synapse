def validate(request):
    if not request:
        raise ValueError("empty request")
    return normalize(request)


def normalize(value):
    return value
