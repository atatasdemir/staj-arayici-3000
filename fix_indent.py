with open("tests/test_app.py", "r", encoding="utf-8") as f:
    lines = f.readlines()
lines[444] = 
'
        assert data["status"] == "running"
'
 + chr(10)
with open("tests/test_app.py", "w", encoding="utf-8") as f:
    f.writelines(lines)
print("Fixed")
