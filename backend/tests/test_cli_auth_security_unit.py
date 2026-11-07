"""Offline account CLI input-safety checks, with no database access."""
from unittest.mock import Mock

import pytest

from app import cli


def run_invalid(argv):
    try:
        return cli.main(argv)
    except SystemExit as exc:
        return exc.code


@pytest.mark.parametrize('argv', [
    ['account-create', 'alice', '--display-name', 'Alice', '--role', 'user', '--password', 'TEST_SECRET_NOT_FOR_OUTPUT'],
    ['account-disable', 'alice', 'TEST_SECRET_NOT_FOR_OUTPUT'],
    ['account-role', 'alice', '--role', 'TEST_SECRET_NOT_FOR_OUTPUT'],
])
def test_invalid_account_arguments_do_not_echo_values(argv, capsys, monkeypatch):
    monkeypatch.setattr(cli, '_run_account', Mock(side_effect=AssertionError('DB operation invoked')))
    assert run_invalid(argv) != 0
    captured = capsys.readouterr()
    assert 'TEST_SECRET_NOT_FOR_OUTPUT' not in captured.out + captured.err


def test_non_account_argument_errors_keep_existing_diagnostics(capsys, monkeypatch):
    monkeypatch.setattr(cli, '_run_model_status', Mock(side_effect=AssertionError('DB operation invoked')))
    assert run_invalid(['model-status', '--not-an-option']) == 2
    assert 'unrecognized arguments: --not-an-option' in capsys.readouterr().err


def test_account_help_remains_available(capsys):
    assert run_invalid(['account-create', '--help']) == 0
    assert 'account-create' in capsys.readouterr().out


def test_password_requires_a_tty(monkeypatch):
    monkeypatch.setattr(cli.sys, 'stdin', Mock(isatty=Mock(return_value=False)))
    monkeypatch.setattr(cli.getpass, 'getpass', Mock(side_effect=AssertionError('TTY check bypassed')))
    with pytest.raises(ValueError, match='terminal required'):
        cli._read_new_password()


def test_password_requires_confirmation_and_is_not_printed(monkeypatch, capsys):
    monkeypatch.setattr(cli.sys, 'stdin', Mock(isatty=Mock(return_value=True)))
    monkeypatch.setattr(cli.sys, 'stderr', Mock(isatty=Mock(return_value=True)))
    monkeypatch.setattr(cli.getpass, 'getpass', Mock(side_effect=['private-value', 'different']))
    with pytest.raises(ValueError, match='password confirmation mismatch'):
        cli._read_new_password()
    assert 'private-value' not in capsys.readouterr().out
