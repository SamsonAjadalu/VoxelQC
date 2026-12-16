import pytest
from scripts.make_demo import generate


@pytest.fixture
def data(tmp_path):
    root = tmp_path / "demo"
    generate(root)
    return root
