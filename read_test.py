with open('tests/test_scrape.py', 'r', encoding='utf-8') as f:
    lines = f.readlines()

for i, line in enumerate(lines):
    if 'def test_start_scrape_requires_a_runnable_source' in line:
        # Print from this line to 10 lines after
        for j in range(i, min(i+30, len(lines))):
            print(f'{j+1}: {lines[j].rstrip()[:120]}')
        break
