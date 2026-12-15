"""Use the actual setup and session flow in tests, with synthetic identities."""


async def sign_in(client, key=None, name="admin", password="synthetic-password"):
    payload = {"name": name, "password": password}
    if key:
        payload["key"] = key
    path = "setup" if key else "login"
    res = await client.post("/api/auth/" + path, json=payload)
    assert res.status_code == 200, res.text
    data = res.json()
    client.headers["X-Portal-Session"] = data["csrf"]
    return data["user"]
