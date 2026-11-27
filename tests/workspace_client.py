from fastapi.testclient import TestClient


def workspace_client(app, *, base_url):
    return TestClient(
        app,
        base_url=base_url,
        headers={"Authorization": f"Bearer {app.state.workspace_token}"},
    )
