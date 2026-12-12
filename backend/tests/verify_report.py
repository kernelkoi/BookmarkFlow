"""Verify the generated design report: text extraction + structure check."""
import re
import sys
import zipfile

path = sys.argv[1]
with zipfile.ZipFile(path) as z:
    xml = z.read("word/document.xml").decode("utf-8")

paras = re.findall(r"<w:p[ >].*?</w:p>", xml, re.S)
lines = []
for p_ in paras:
    texts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", p_, re.S)
    line = "".join(texts)
    if line.strip():
        lines.append(line)

# word count (CJK chars + latin words)
text = "".join(lines)
cjk = len(re.findall(r"[一-鿿]", text))
latin = len(re.findall(r"[A-Za-z]+", text))
print(f"paragraphs: {len(lines)}")
print(f"CJK chars: {cjk}, latin words: {latin}, approx total: {cjk + latin}")

# check key sections present
required = [
    "项目需求分析", "功能需求", "非功能需求", "系统设计", "技术选型",
    "系统架构", "数据库设计", "系统详细设计", "书签 HTML 解析模块",
    "MCP Server 模块", "链接健康检测模块", "网站监控模块", "降级策略",
    "系统测试", "功能测试", "亮点与创新", "总结与展望",
]
missing = [r for r in required if r not in text]
print("missing sections:", missing if missing else "NONE - all present")

# check headings hierarchy (w:pStyle)
styles = re.findall(r'<w:pStyle w:val="([^"]+)"', xml)
from collections import Counter
print("heading styles used:", Counter(styles).most_common(6))