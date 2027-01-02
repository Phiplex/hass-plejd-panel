"""plejd_words.py is shared with pyplejd-ble-log (see the file's header): this copy must be the agreed one."""

import hashlib
import pathlib

from custom_components.plejd_panel import plejd_words

# SHARED_VERSION -> SHA-256 of the file. Add a line for each new version, the same in both repos.
FINGERPRINTS = {
    1: "1105dc56727d463fc94897b26930bde09c48d9c5984eb858cd0675c27a32a2bd",
}


def test_shared_file_is_the_agreed_copy():
    digest = hashlib.sha256(pathlib.Path(plejd_words.__file__).read_bytes()).hexdigest()
    assert FINGERPRINTS.get(plejd_words.SHARED_VERSION) == digest, (
        "plejd_words.py differs from the agreed copy of its SHARED_VERSION: change it in pyplejd-ble-log, raise "
        "SHARED_VERSION, add its fingerprint here in both repos and copy the file unchanged to the other repo"
    )
