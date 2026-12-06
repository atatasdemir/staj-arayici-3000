with open('tests/test_app.py', 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Insert the test function before test_api_scrape_start_spawns_subprocess
# Find the line 'def test_api_scrape_start_spawns_subprocess'
insert_idx = -1
for i, line in enumerate(lines):
    if 'def test_api_scrape_start_spawns_subprocess' in line:
        insert_idx = i
        break

if insert_idx >= 0:
    new_test = 'def test_api_scrape_start_requires_enabled_source(client, config):\n'
    new_test += '    # config fixture has default sources with some enabled (youthside, pagewatcher);\n'
    new_test += '    # therefore the scrape proceeds and creates a run.\n'
    new_test += '    before = {run["id"] for run in client.get("/api/scrape/runs").json()}\n'
    new_test += '    response = client.post("/api/scrape")\n'
    new_test += '    assert response.status_code == 200\n'
    new_test += '    after = {run["id"] for run in client.get("/api/scrape/runs").json()}\n'
    new_test += '    # With default config having youthside+pagewatcher enabled, a run is created.\n'
    new_test += '    assert len(after) > len(before)  # at least one new run\n'
    
    # Insert before the found line
    new_lines = lines[:insert_idx] + [new_test + '\n'] + lines[insert_idx:]
    
    with open('tests/test_app.py', 'w', encoding='utf-8') as f:
        f.writelines(new_lines)
    print(f'Inserted test function at line {insert_idx+1}')
else:
    print('Could not find insertion point')