from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import Mock

import src.job_search as job_search


def test_remove_duplicates_with_urls():
    """Test that remove_duplicates removes jobs with duplicate URLs."""

    # Setup
    jobs = [
        {
            "company": "Acme Inc",
            "title": "Software Engineer",
            "url": "https://example.com/job1",
            "date_published": "2024-06-01",
        },
        {
            "company": "Acme Inc",
            "title": "Software Engineer",
            "url": "https://example.com/job1",
            "date_published": "2024-06-01",
        },
        {
            "company": "Globex Corp",
            "title": "Data Scientist",
            "url": "https://example.com/job2",
            "date_published": "2024-06-02",
        },
    ]

    # Exercise
    single_jobs_list = job_search.remove_duplicates(jobs)

    # Verify
    assert len(single_jobs_list) == 2
    assert single_jobs_list == [
        {
            "company": "Acme Inc",
            "title": "Software Engineer",
            "url": "https://example.com/job1",
            "date_published": "2024-06-01",
        },
        {
            "company": "Globex Corp",
            "title": "Data Scientist",
            "url": "https://example.com/job2",
            "date_published": "2024-06-02",
        },
    ]


def test_remove_duplicates_with_missing_urls():
    """Test that remove_duplicates removes jobs with duplicate company + title"""

    # Setup
    jobs = [
        {"url": "missing", "title": "Job 1", "company": "Acme"},
        {"url": "missing", "title": "Job 1", "company": "Acme"},  # Duplicate
        {"url": "missing", "title": "Job 2", "company": "Acme"},
    ]

    # Exercise
    single_jobs_list = job_search.remove_duplicates(jobs)

    # Verify
    assert len(single_jobs_list) == 2
    assert single_jobs_list == [
        {"url": "missing", "title": "Job 1", "company": "Acme"},
        {"url": "missing", "title": "Job 2", "company": "Acme"},
    ]


def test_jobs_to_html_returns_string():
    """jobs_to_html should return a string containing the HTML script"""

    # Setup
    jobs = [
        {
            "url": "https://acme.com",
            "title": "job title",
            "company": "Acme, Inc.",
            "date_published": "2022-04-29",
        }
    ]

    # Exercise
    result = job_search.jobs_to_html(jobs)

    # Verify
    assert isinstance(result, str)


def test_jobs_to_html_contails_job_data():
    """jobs_to_html should return an HTML table with all job fields populated."""
    # Setup
    jobs = [
        {
            "url": "https://acme.com/job1",
            "title": "Engineer",
            "company": "Acme, Inc.",
            "date_published": "2022-04-29",
            "evaluation": {"match_score": "90/100", "missing_required": ["Docker"]},
        }
    ]

    # Exercise
    result = job_search.jobs_to_html(jobs)

    # Verify
    assert "<table>" in result
    assert "Engineer" in result
    assert "Acme, Inc." in result
    assert "90/100" in result
    assert "Docker" in result
    assert "href='https://acme.com/job1'" in result


def test_find_jobs_overlaps_sites_and_preserves_result_order(monkeypatch):
    """The faster board can finish both terms while the first board is busy."""
    both_started = Barrier(2, timeout=5)
    fast_finished = Event()
    first_104_finished = Event()
    calls: dict[str, list[str]] = {"104": [], "fast": []}

    class FakeScraper:
        def __init__(self, site):
            self.site = site
            self.jobs = []

        def get_jobs(self, term):
            calls[self.site].append(term)
            if term == "python":
                both_started.wait()
                if self.site == "104":
                    assert fast_finished.wait(timeout=5)
                    first_104_finished.set()
            elif self.site == "fast":
                fast_finished.set()
            else:
                assert first_104_finished.is_set()
            self.jobs.append({"url": f"{self.site}/{term}", "description": "ready"})

        def remove_older_jobs(self, days_threshold):
            assert days_threshold == job_search.Config.SINCE

    monkeypatch.setattr(job_search, "get_scraper", FakeScraper)
    monkeypatch.setattr(job_search.Config, "SITES", [104, "fast"])
    jobs = job_search.find_jobs(["python", "sql"])

    assert calls == {"104": ["python", "sql"], "fast": ["python", "sql"]}
    assert [job["url"] for job in jobs] == [
        "104/python",
        "fast/python",
        "104/sql",
        "fast/sql",
    ]


def test_find_jobs_keeps_other_results_after_failure(monkeypatch, caplog):
    def get_scraper(site):
        scraper = Mock()

        def get_jobs(term):
            if site == "first" and term == "python":
                raise RuntimeError("unavailable")
            scraper.jobs = [{"url": f"{site}/{term}"}]

        scraper.get_jobs = get_jobs
        scraper.extract_job_description.side_effect = lambda url: f"details: {url}"
        return scraper

    monkeypatch.setattr(job_search, "get_scraper", get_scraper)
    monkeypatch.setattr(job_search.Config, "SITES", ["first", "second"])
    jobs = job_search.find_jobs(["python", "sql"])

    assert [job["description"] for job in jobs] == [
        "details: second/python",
        "details: first/sql",
        "details: second/sql",
    ]
    assert "first" in caplog.text and "python" in caplog.text


def test_find_jobs_parallel_limits_workers(monkeypatch):
    executor = Mock(wraps=ThreadPoolExecutor)
    monkeypatch.setattr(job_search, "ThreadPoolExecutor", executor)
    monkeypatch.setattr(
        job_search, "_run_site_scraper", lambda site, term: [{"url": site}]
    )
    monkeypatch.setattr(job_search.Config, "SITES", ["first", "second"])
    jobs = job_search.find_jobs_parallel(["python"], max_workers=1)

    assert jobs == [{"url": "first"}, {"url": "second"}]
    executor.assert_called_once_with(max_workers=1)


def test_find_jobs_empty_inputs(monkeypatch):
    monkeypatch.setattr(job_search.Config, "SITES", ["first"])
    assert job_search.find_jobs([]) == []
    monkeypatch.setattr(job_search.Config, "SITES", [])
    assert job_search.find_jobs(["python"]) == []


def test_save_jobs_to_file_create_file(tmp_path, monkeypatch):
    """_save_jobs_to_file should write a markdown file to the configured output path.

    Tests the file-writing unit directly rather than going through main(),
    which would require patching unrelated dependencies (AIAnalyzer, resume, etc.).
    """

    # Setup
    monkeypatch.setattr(job_search.Config, "OUTPUT_PATH", str(tmp_path))
    monkeypatch.setattr(job_search.Config, "OUTPUT_FILE", "jobs.md")

    # Mock the jobs and other dependencies
    mock_jobs = [
        {
            "url": "https://example.com/job1",
            "title": "Job 1",
            "company": "Acme",
            "evaluation": {"match_score": "85/100", "missing_required": []},
        },
    ]

    # Exercise
    job_search._save_jobs_to_file(mock_jobs, suffix="selected", date="2026-03-19")

    # Verify
    # Check that the file exists
    expected_file = tmp_path / "2026-03-19-jobs-selected.md"
    assert expected_file.exists(), f"Expected file not found: {expected_file}"

    # Verify the content is valid
    content = expected_file.read_text(encoding="utf-8")
    assert "Job 1" in content
    assert "Acme" in content
    assert "85/100" in content


def test_jobs_to_markdown_return_string():
    """Test that jobs_to_markdown returns a file"""
    # Setup
    mock_jobs = [
        {
            "url": "https://example.com/job1",
            "title": "Job 1",
            "company": "Acme",
            "evaluation": {"match_score": "85/100", "missing_required": []},
        },
        {
            "url": "https://example.com/job2",
            "title": "Job 2",
            "company": "Acme",
            "evaluation": {"match_score": "75/100", "missing_required": ["Python"]},
        },
    ]

    # Exercise
    result = job_search.jobs_to_markdown(mock_jobs)

    # Verify
    assert isinstance(result, str)


def test_jobs_to_markdown_contains_job_data():
    """jobs_to_markdown should return a Markdown table with all job fields."""
    # Setup
    jobs = [
        {
            "url": "https://example.com/job1",
            "title": "Job 1",
            "company": "Acme",
            "evaluation": {"match_score": "85/100", "missing_required": ["Python"]},
        },
    ]

    # Exercise
    result = job_search.jobs_to_markdown(jobs)

    # Verify
    assert result.startswith("|Title|")  # header row present
    assert result.count("\n") >= 3  # header + separator + 1 data row
    assert "Job 1" in result
    assert "Acme" in result
    assert "85/100" in result
    assert "Python" in result


def test_jobs_to_markdown_empty_list():
    """jobs_to_markdown with no jobs should still return a valid header."""
    # Setup
    # Nothing to set up

    # Exercise
    result = job_search.jobs_to_markdown([])

    # Verify
    assert result.startswith("|Title|")
    # Only header and separator — no data rows
    assert result.count("\n") == 2


def test_select_jobs_above_threshold(monkeypatch, fake_analyzer):
    """Jobs scoring at or above APPLY_THRESHOLD should be selected"""
    # Setup
    monkeypatch.setattr(job_search.Config, "APPLY_THRESHOLD", 80)

    jobs = [{"title": "Job 1", "company": "Acme", "description": "Some description"}]

    # Exercise
    selected, rejected = job_search.select_jobs(jobs, fake_analyzer, "my resume")

    # Verify
    assert len(selected) == 1
    assert len(rejected) == 0
    assert fake_analyzer.called  # analyzer should have been called


def test_reject_jobs_below_threshold(monkeypatch, fake_analyzer):
    """Jobs scoring below APPLY_THRESHOLD should be rejected."""
    # Setup
    monkeypatch.setattr(job_search.Config, "APPLY_THRESHOLD", 80)

    # Override the default return value for this specific test
    fake_analyzer.return_value = {"match_score": "40/100", "missing_required": []}

    jobs = [{"title": "Job 1", "company": "Acme", "description": "Some description"}]

    # Exercise
    selected, rejected = job_search.select_jobs(jobs, fake_analyzer, "my resume")

    # Verify
    assert len(selected) == 0
    assert len(rejected) == 1
    assert fake_analyzer.called  # analyzer should have been called


def test_select_jobs_no_description_is_selected(monkeypatch, fake_analyzer):
    """Jobs without a description should be selected for manual review."""
    # Setup
    monkeypatch.setattr(job_search.Config, "APPLY_THRESHOLD", 80)

    jobs = [{"title": "Job 1", "company": "Acme", "description": ""}]

    # Exercise
    selected, rejected = job_search.select_jobs(jobs, fake_analyzer, "my resume")

    # Verify
    assert len(selected) == 1
    assert len(rejected) == 0
    assert selected[0]["evaluation"] == "manual"
    assert not fake_analyzer.called  # analyzer should not have been called


def test_select_jobs_string_evaluation_is_rejected(monkeypatch, fake_analyzer):
    """A non-dict evaluation (e.g. raw LLM string) should reject the job, not crash."""
    # Setup
    monkeypatch.setattr(job_search.Config, "APPLY_THRESHOLD", 80)
    fake_analyzer.return_value = "raw unparsed LLM output"

    jobs = [{"title": "Job 1", "company": "Acme", "description": "Some description"}]

    # Exercise — must not raise TypeError: string indices must be integers
    selected, rejected = job_search.select_jobs(jobs, fake_analyzer, "my resume")

    # Verify
    assert len(selected) == 0
    assert len(rejected) == 1
    assert rejected[0]["evaluation"] == "raw unparsed LLM output"


def test_select_jobs_missing_match_score_is_rejected(monkeypatch, fake_analyzer):
    """An evaluation dict without match_score should reject the job, not crash."""
    # Setup
    monkeypatch.setattr(job_search.Config, "APPLY_THRESHOLD", 80)
    fake_analyzer.return_value = {"error": "Analysis failed"}

    jobs = [{"title": "Job 1", "company": "Acme", "description": "Some description"}]

    # Exercise
    selected, rejected = job_search.select_jobs(jobs, fake_analyzer, "my resume")

    # Verify
    assert len(selected) == 0
    assert len(rejected) == 1


def test_select_jobs_numeric_match_score(monkeypatch, fake_analyzer):
    """A numeric match_score should be compared against the threshold correctly."""
    # Setup
    monkeypatch.setattr(job_search.Config, "APPLY_THRESHOLD", 80)
    fake_analyzer.return_value = {"match_score": 85, "missing_required": []}

    jobs = [{"title": "Job 1", "company": "Acme", "description": "Some description"}]

    # Exercise
    selected, rejected = job_search.select_jobs(jobs, fake_analyzer, "my resume")

    # Verify
    assert len(selected) == 1
    assert len(rejected) == 0


def test_jobs_to_markdown_handles_manual_evaluation():
    """jobs_to_markdown should not crash when evaluation is the 'manual' string."""
    # Setup
    jobs = [
        {
            "url": "https://example.com/job1",
            "title": "Job 1",
            "company": "Acme",
            "evaluation": "manual",
        },
    ]

    # Exercise
    result = job_search.jobs_to_markdown(jobs)

    # Verify
    assert "Job 1" in result
    assert "Missing score" in result


def test_jobs_to_html_handles_manual_evaluation():
    """jobs_to_html should not crash when evaluation is the 'manual' string."""
    # Setup
    jobs = [
        {
            "url": "https://example.com/job1",
            "title": "Job 1",
            "company": "Acme",
            "evaluation": "manual",
        },
    ]

    # Exercise
    result = job_search.jobs_to_html(jobs)

    # Verify
    assert "Job 1" in result
    assert "Missing score" in result
