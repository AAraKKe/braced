# bytes of native stack per level [{"k": ...}]: resident part of a new thread's stack after dumps of 126 levels and of 1
import sys, threading, re
lib, where = sys.argv[1:3]; sys.path.insert(0, where); m = __import__(lib)
def deep(d):
    top = cur = []
    for _ in range(d): nxt = []; cur.append({"k": nxt, "n": 1}); cur = nxt
    return top
threading.stack_size(4 << 20)
def rss(doc):
    out = []
    def f():
        m.dumps(doc); here = None
        for l in open("/proc/thread-self/syscall"): sp = int(l.split()[-2], 16)
        s = open("/proc/self/smaps").read()
        for b in re.split(r"\n(?=[0-9a-f]+-[0-9a-f]+ )", s):
            a, e = (int(x, 16) for x in b.split()[0].split("-"))
            if a <= sp < e: out.append(int(re.search(r"Rss:\s+(\d+)", b)[1]))
    t = threading.Thread(target=f); t.start(); t.join(); return out[0]
docs = [deep(1), deep(126)]
m.dumps(docs[1])
a = [rss(docs[0]) for _ in range(3)]; b = [rss(docs[1]) for _ in range(3)]
print(lib, sys.version.split()[0], sys.maxsize > 2**32, a, b, "KB;", round((min(b) - min(a)) * 1024 / 125), "bytes per level")
