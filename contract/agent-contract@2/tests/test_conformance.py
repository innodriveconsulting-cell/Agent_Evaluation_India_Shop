import os

import pytest
from conformance import check_all

URL = os.environ.get("AGENT_CONTRACT_URL")
# The app the suite drives (it makes model calls: a cheap one; checked with deepseek-flash).
APP = os.environ.get("AGENT_CONTRACT_APP", "deepseek-flash")


@pytest.mark.skipif(not URL, reason="AGENT_CONTRACT_URL is not set")
def test_backend_conforms():
    check_all(URL, os.environ["AGENT_CONTRACT_KEY"], APP)
