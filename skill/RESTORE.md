# 恢复技能

重装/清空后在本机执行：

```bash
curl -L https://api.github.com/repos/stitchcc626/cloudmac-pub/contents/skill/cloudmac.py | python3 -c "import sys,json,base64;print(base64.b64decode(json.load(sys.stdin)['content']).decode())" > cloudmac.py
```

或直接：`python3 cloudmac.py restore`（需已有 cloudmac.py 本体）。
