from contextlib import nullcontext


class FakeTicketRepository:
    def __init__(self):
        self.deliveries = {}
        self.outcomes = {}
        self.handoffs = []
        self.investigations = {}

    def create(self, ticket):
        pass

    def claim(self, key, ticket_id, body):
        if key in self.deliveries:
            if self.deliveries[key] != "sent":
                raise RuntimeError("requires reconciliation")

            return False

        self.deliveries[key] = "claimed"

        return True

    def delivered(self, key):
        self.deliveries[key] = "sent"

    def handoff(self, ticket_id, reason):
        self.handoffs.append(reason)

    def open_investigation(self, ticket_id, investigation):
        self.investigations.setdefault(ticket_id, investigation)

    def finalize(self, ticket_id, details):
        self.outcomes[ticket_id] = details

    def lock(self, ticket_id):
        return nullcontext()


def post_resume(client, url, **kwargs):
    payload = kwargs.get("json")

    if (
        url.endswith("/resume")
        and isinstance(payload, dict)
        and "interrupt_id" not in payload
    ):
        pending = client.get(url.removesuffix("/resume") + "/pending")
        kwargs["json"] = {
            **payload,
            "interrupt_id": pending.json().get("interrupt_id", "expired"),
        }

    return client.post(url, **kwargs)
