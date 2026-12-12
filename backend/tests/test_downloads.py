from pathlib import Path
import hashlib
import os

import pytest
from pydantic import ValidationError

from carlo.downloads import DeliveryError, _copy_artifacts, archived_file
from carlo.models import Event
from carlo.planning import DeliveryArtifact, DeliveryContract, require_delivery
from tests.fakes import delivery_contract


def contract(path: str) -> DeliveryContract:
    return DeliveryContract.model_validate({**delivery_contract('make package'), 'artifacts': [{'path': path}]})


@pytest.mark.parametrize('path', ['/etc/passwd', '../secret', 'a/../secret', './app.zip', 'a//file', 'a/'])
def test_artifact_paths_cannot_escape_or_be_ambiguous(path):
    with pytest.raises(ValidationError):
        DeliveryArtifact(path=path)


def test_archive_is_private_immutable_and_preserves_binary_bytes(tmp_path):
    repository = tmp_path / 'repo'
    repository.mkdir()
    source = repository / 'App.zip'
    contents = b'\x00\xffpackaged app\x00'
    source.write_bytes(contents)
    destination = tmp_path / 'downloads' / 'version'
    files = _copy_artifacts(repository, destination, contract('App.zip'))
    source.unlink()
    archived = destination / files[0]['id']
    assert archived.read_bytes() == contents
    assert files[0]['sha256'] == hashlib.sha256(contents).hexdigest()
    assert archived.stat().st_mode & 0o777 == 0o600
    assert destination.stat().st_mode & 0o777 == 0o700
    event = Event(payload={'archive_id': 'version', 'files': files})
    assert archived_file(tmp_path, event, files[0]['id']) == (archived, 'App.zip')
    with pytest.raises(DeliveryError, match='not found'):
        archived_file(tmp_path, event, '../outside')
    archived.unlink()
    archived.symlink_to(tmp_path / 'outside')
    with pytest.raises(DeliveryError, match='missing'):
        archived_file(tmp_path, event, files[0]['id'])


@pytest.mark.parametrize('kind', ['missing', 'directory', 'symlink', 'internal_symlink', 'parent_symlink', 'hardlink', 'fifo', 'hidden', 'git_metadata'])
def test_bad_delivery_is_rejected_without_partial_archives(tmp_path: Path, kind):
    repository = tmp_path / 'repo'
    repository.mkdir()
    secret = tmp_path / 'secret'
    secret.write_text('must not be downloadable')
    path = 'App.zip'
    target = repository / path
    if kind == 'directory':
        target.mkdir()
    elif kind == 'symlink':
        target.symlink_to(secret)
    elif kind == 'internal_symlink':
        (repository / 'real.zip').write_text('archive')
        target.symlink_to(repository / 'real.zip')
    elif kind == 'parent_symlink':
        (repository / 'parent').symlink_to(tmp_path, target_is_directory=True)
        path = 'parent/secret'
    elif kind == 'hardlink':
        os.link(secret, target)
    elif kind == 'fifo':
        os.mkfifo(target)
    elif kind == 'hidden':
        path = '.env'
        (repository / path).write_text('credential')
    elif kind == 'git_metadata':
        path = '.git/config'
        (repository / '.git').mkdir()
        (repository / path).write_text('remote credentials')
    destination = tmp_path / 'archive'
    with pytest.raises((DeliveryError, OSError)):
        _copy_artifacts(repository, destination, contract(path))
    assert not destination.exists()


def test_integration_commands_are_part_of_the_completion_contract():
    metadata = {'delivery': {**delivery_contract('make package'), 'integration_commands': ['make integration-test']},
                'validation_commands': ['make package']}
    with pytest.raises(ValueError, match='integration commands'):
        require_delivery(metadata)
    metadata['validation_commands'].append('make integration-test')
    assert require_delivery(metadata).integration_commands == ['make integration-test']
