import re

text = open("app.log", encoding="utf-8", errors="ignore").read()
rows = re.findall(r"COST session=(\S+) prompt=(\d+) completion=(\d+) yuan=([\d.]+)", text)

total = sum(float(r[3]) for r in rows)
print(f"共 {len(rows)} 次请求，累计 ¥{total:.4f}")
if rows:
    print(f"平均每次 ¥{total/len(rows):.4f}")