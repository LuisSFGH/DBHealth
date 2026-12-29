import pytest

from dbhealth.core.units import MB, format_size


@pytest.mark.parametrize("size,text", [
    (0, "0 bytes"),
    (8192, "8.0 kB"),
    (27 * MB, "27.0 MB"),
    (2254857830, "2.1 GB"),
    (3 * 1024 * 1024 * MB, "3.0 TB"),
    (5000 * 1024 * 1024 * MB, "5,000.0 TB"),
])
def test_format_size(size, text):
    assert format_size(size) == text
