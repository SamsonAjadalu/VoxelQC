def put_current_review(client, url, *, json):
    """Express an intentional review of the input version served by this client."""
    context = client.get(url + "/context")
    assert context.status_code == 200, context.json
    return client.put(url, json={**json, "review_revision": context.json["revision"]})
