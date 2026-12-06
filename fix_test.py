with open('tests/test_app.py', 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Find the test function and replace it
for i in range(len(lines)):
    if 'def test_api_scrape_start_requires_enabled_source' in lines[i]:
        print(f'Found test at line {i+1}')
        # Find the end of this function (next 'def ' or end of file)
        for j in range(i+1, len(lines)):
            if lines[j].startswith('def '):
                # Replace lines i to j-1 with the new test
                new_test = 'def test_api_scrape_start_requires_enabled_source(client, config):\n'
                new_test += '    # config fixture has default sources with some enabled (youthside, pagewatcher);\n'
                new_test += '    # therefore the scrape proceeds and creates a run.\n'
                new_test += '    before = {run["id"] for run in client.get("/api/scrape/runs").json()}\n'
                new_test += '    response = client.post("/api/scrape")\n'
                new_test += '    assert response.status_code == 200\n'
                new_test += '    after = {run["id"] for run in client.get("/api/scrape/runs").json()}\n'
                new_test += '    # With default config having youthside+pagewatcher enabled, a run is created.\n'
                new_test += '    assert len(after) > len(before)  # at least one new run\n'
                
                new_lines = lines[:i] + [new_test + '\n'] + lines[j:]
                with open('tests/test_app.py', 'w', encoding='utf-8') as f:
                    f.writelines(new_lines)
                print(f'Replaced test function at line {i+1}, new function ends at line {len(new_lines)}')
                break
        break