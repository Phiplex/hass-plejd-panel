import pytest


@pytest.fixture(autouse=True)
def auto_enable(enable_custom_integrations):
    yield
