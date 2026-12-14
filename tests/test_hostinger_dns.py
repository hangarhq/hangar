import importlib.util
import pathlib

import pytest

spec = importlib.util.spec_from_file_location(
    "hostinger_dns", pathlib.Path(__file__).parent.parent / "preview" / "hostinger_dns.py")
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)


@pytest.mark.parametrize("domain", ["vm.usehangar.ai", "*.vm.usehangar.ai", "vm.usehangar.ai."])
def test_record_name(domain):
    assert h.record_name(domain) == "_acme-challenge.vm"


def test_record_name_hors_zone():
    with pytest.raises(SystemExit):
        h.record_name("vm.example.com")
