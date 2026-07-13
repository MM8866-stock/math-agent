def test_import_job_routes_are_registered():
    from app.api.imports import router

    paths = {route.path for route in router.routes}

    assert "/imports" in paths
    assert "/imports/{job_id}" in paths
