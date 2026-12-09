# Run INSIDE the api container (see loadtest/README.md): creates 200 funded wallets
# and an API client for the load test. Prints the key on the last line.
from api.models import ApiClient
from ledger.models import Account, AccountKind
from ledger.services import Line, post_entry

Account.objects.get_or_create(
    code="settlement:agent-network",
    defaults={"name": "Agent network", "kind": AccountKind.SETTLEMENT},
)
for i in range(200):
    code = f"wallet:load-{i:03d}"
    _, created = Account.objects.get_or_create(
        code=code, defaults={"name": f"Load {i}", "kind": AccountKind.CUSTOMER_WALLET}
    )
    if created:
        post_entry(
            f"load test funding {code}",
            [Line("settlement:agent-network", -1_000_000), Line(code, 1_000_000)],
        )
_, key = ApiClient.create_with_key("load-test")
print(key)
