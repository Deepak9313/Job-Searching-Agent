from src.india_geo import is_india_job, location_match_score


def test_india_locations_accepted():
    assert is_india_job("Bengaluru, Karnataka, India")
    assert is_india_job("Hyderabad, Telangana")
    assert is_india_job("Gurugram, NCR")
    assert is_india_job("Remote, IN")
    assert is_india_job("Remote", "Must be based in India (IST hours)")


def test_foreign_locations_rejected():
    assert not is_india_job("San Francisco, CA, United States")
    assert not is_india_job("London, United Kingdom")
    assert not is_india_job("Remote - US")
    assert not is_india_job("Remote", "Work from anywhere in the United States or Canada")
    assert not is_india_job("Singapore")


def test_preferred_location_scoring():
    assert location_match_score("Bengaluru, India", "Bangalore") == 1.0
    assert location_match_score("Gurugram, Haryana", "Delhi NCR") == 1.0
    assert location_match_score("Pune, India", "Bangalore") < 1.0
