from tests.test_scrape import make_listing

# Simple test
item2 = make_listing(description="test desc")
print("description:", item2.description)
item3 = make_listing(title="Test", company="Co")
print("title:", item3.title, "company:", item3.company, "location:", item3.location, "url:", item3.url)
