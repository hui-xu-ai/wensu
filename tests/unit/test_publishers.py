"""The curated publisher list (ADR 0019): every entry maps a DOI prefix to the host it serves.

A publisher missing from this list is not a permissions problem and not a page problem — the
read is refused before any navigation, with `unsupported_site` and 0 quota. That is why each
entry is worth a test: its absence is invisible until someone tries that publisher's article
(2026-12-09 report B: `10.1089`, Mary Ann Liebert, refused without opening a page).
"""

from __future__ import annotations

from scholar_search.core.publishers import publisher_domains, publisher_for_doi, publisher_for_host


def test_liebert_is_reachable_by_doi_prefix() -> None:
    """`10.1089` is Mary Ann Liebert (Soft Robotics). Missing, it answered `unsupported_site`."""

    publisher = publisher_for_doi("10.1089/soro.2019.0115")
    assert publisher is not None
    assert publisher.name == "liebert"
    # The landing host travels with the publisher: the page spec's domains come from `hosts()`,
    # so a DOI that resolves onto the mainland platform must have that host here or the read is
    # refused after the navigation (2026-12-09, `policy.domain` at sage.cnpereading.com).
    assert publisher.hosts() == ("liebertpub.com", "sage.cnpereading.com")


def test_liebert_host_is_allowed_for_navigation() -> None:
    """Both hosts have to be in the list the policy checks, or the navigation is refused."""

    domains = publisher_domains()
    assert "liebertpub.com" in domains
    assert "sage.cnpereading.com" in domains
    # `www.` is covered by the "domain or any subdomain" rule, so it must not be listed twice.
    assert "www.liebertpub.com" not in domains


def test_the_article_host_resolves_back_to_its_publisher() -> None:
    for host in ("www.liebertpub.com", "sage.cnpereading.com"):
        publisher = publisher_for_host(host)
        assert publisher is not None, host
        assert publisher.name == "liebert", host


def test_a_host_nobody_observed_is_still_refused() -> None:
    """The list stays curated: only the hosts that were actually seen are allowed."""

    assert publisher_for_host("wiley.cnpereading.com") is None
    assert publisher_for_host("liebert.example.com") is None
