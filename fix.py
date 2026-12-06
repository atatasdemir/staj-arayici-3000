import re
with open('tests/test_app.py', 'r', encoding='utf-8') as f:
    content = f.read()
content = content.replace('            assert data[\
status\] == \running\', '        assert data[\status\] == \running\')
with open('tests/test_app.py', 'w', encoding='utf-8') as f:
    f.write(content)
print('Done')
