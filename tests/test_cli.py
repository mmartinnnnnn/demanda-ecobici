from __future__ import annotations

import httpx
import pytest

from ecobici.ingest import cli


def _raise_status(code: int):
    def fake_download(url, dest_dir, **kw):
        request = httpx.Request("GET", url)
        raise httpx.HTTPStatusError(
            "x", request=request, response=httpx.Response(code, request=request)
        )

    return fake_download


def test_trips_skip_missing_returns_zero_on_404(monkeypatch):
    monkeypatch.setattr(cli, "download", _raise_status(404))
    assert cli.run_trips("postgresql://no-se-usa", 2031, skip_missing=True) == 0


def test_trips_404_without_skip_is_an_error(monkeypatch):
    monkeypatch.setattr(cli, "download", _raise_status(404))
    with pytest.raises(ValueError, match="HTTP 404"):
        cli.run_trips("postgresql://no-se-usa", 2031)


def test_trips_other_http_errors_are_not_skipped(monkeypatch):
    monkeypatch.setattr(cli, "download", _raise_status(500))
    with pytest.raises(ValueError, match="HTTP 500"):
        cli.run_trips("postgresql://no-se-usa", 2031, skip_missing=True)


def test_trips_without_file_or_url_parses():
    args = cli.build_parser().parse_args(["trips", "--year", "2025"])
    assert args.file is None and args.url is None and args.mode == "hourly"
