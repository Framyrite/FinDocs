from uuid import uuid4


def isolated_test_peer():
    value = uuid4().int
    return (f"10.{value % 256}.{(value // 256) % 256}.1", 55000)
