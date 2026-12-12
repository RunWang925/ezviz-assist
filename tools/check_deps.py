"""体检打包产物的原生依赖，确认「全新机器」能直接跑起来。

为什么需要这个：PyInstaller 只收集它分析到的二进制，但它不会告诉你
「某个 pyd 还依赖一个本机装了、客户机没装的 VC++ DLL」。本机开发环境
往往早装了 VC++ 2015-2022 运行库，所以本地跑得好好的，装到客户机就
弹「无法启动此程序，因为计算机中丢失 MSVCP140.dll」。

用法：
    python tools/check_deps.py dist/ESEzvizAssist

退出码 0 = 无缺失；1 = 有缺失（会列出来，并说明补哪个）。
"""
import collections
import os
import struct
import sys

# Windows 10/11 干净安装必然存在的系统 DLL（含 UCRT 转发层）。
# 不在此表、也不在包内的，就是「客户机可能没有」的第三方依赖。
SYS = {
    "kernel32.dll", "kernelbase.dll", "ntdll.dll", "user32.dll", "gdi32.dll",
    "advapi32.dll", "ole32.dll", "oleaut32.dll", "shell32.dll", "shlwapi.dll",
    "comctl32.dll", "comdlg32.dll", "ws2_32.dll", "version.dll", "bcrypt.dll",
    "crypt32.dll", "ncrypt.dll", "bcryptprimitives.dll", "rpcrt4.dll",
    "secur32.dll", "iphlpapi.dll", "netapi32.dll", "mpr.dll", "psapi.dll",
    "setupapi.dll", "userenv.dll", "wtsapi32.dll", "powrprof.dll", "imm32.dll",
    "winmm.dll", "wininet.dll", "winhttp.dll", "uxtheme.dll", "dwmapi.dll",
    "msvcrt.dll", "ucrtbase.dll", "opengl32.dll", "glu32.dll", "d3d11.dll",
    "dxgi.dll", "dwrite.dll", "d2d1.dll", "msimg32.dll", "dbghelp.dll",
    "dnsapi.dll", "mswsock.dll", "normaliz.dll", "wsock32.dll", "authz.dll",
    "cfgmgr32.dll", "clbcatq.dll", "propsys.dll", "wldap32.dll",
    "wintrust.dll", "imagehlp.dll", "shcore.dll", "d3d9.dll", "dsound.dll",
    # 以下是实体文件而非 api-ms-win 转发层，但同属系统自带组件：
    "pdh.dll",            # 性能计数器（psutil）
    "urlmon.dll",         # OLE/IE 组件（pythoncom）
    "oleacc.dll",         # 辅助功能（pythoncom）
    "winspool.drv",       # 打印子系统
    "msacm32.dll", "avifil32.dll", "msvfw32.dll",
    "winsta.dll", "netutils.dll", "srvcli.dll", "samcli.dll",
}

# 常见的「客户机可能没装」的依赖 → 补法
HINT = {
    "msvcp140.dll": "VC++ 2015-2022 运行库（x64）",
    "msvcp140_1.dll": "VC++ 2015-2022 运行库（x64）",
    "msvcp140_2.dll": "VC++ 2015-2022 运行库（x64）",
    "vcruntime140.dll": "VC++ 2015-2022 运行库（x64）",
    "vcruntime140_1.dll": "VC++ 2015-2022 运行库（x64）",
    "concrt140.dll": "VC++ 2015-2022 运行库（x64）",
    "vcomp140.dll": "VC++ 2015-2022 运行库（OpenMP）",
    "d3dcompiler_47.dll": "Windows 更新 KB4019990",
    "api-ms-win-core-path-l1-1-0.dll": "需要 Windows 8.1 及以上",
}


def read_imports(path):
    """读 PE 导入表里的 DLL 名列表。纯 struct 解析，不依赖 pefile。"""
    with open(path, "rb") as fh:
        data = fh.read()
    if len(data) < 0x40 or data[:2] != b"MZ":
        return []
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        return []
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    optsz = struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    ddoff = opt + (112 if magic == 0x20B else 96)
    imp_rva = struct.unpack_from("<I", data, ddoff + 8)[0]
    if not imp_rva:
        return []

    secs = []
    so = opt + optsz
    for i in range(nsec):
        b = so + i * 40
        vsz, va, rsz, raw = struct.unpack_from("<IIII", data, b + 8)
        secs.append((va, vsz, raw, rsz))

    def rva2off(rva):
        for va, vsz, raw, rsz in secs:
            if va <= rva < va + max(vsz, rsz):
                return raw + (rva - va)
        return None

    off = rva2off(imp_rva)
    if off is None:
        return []
    out = []
    while True:
        desc = data[off:off + 20]
        if len(desc) < 20 or desc == b"\0" * 20:
            break
        name_rva = struct.unpack_from("<I", desc, 12)[0]
        if not name_rva:
            break
        n_off = rva2off(name_rva)
        if n_off is None:
            break
        end = data.index(b"\0", n_off)
        out.append(data[n_off:end].decode("ascii", "replace"))
        off += 20
    return out


def check(root):
    # 打包目录结构：<root>/ESEzvizAssist.exe + <root>/_internal/*.dll
    internal = os.path.join(root, "_internal")
    scan_root = internal if os.path.isdir(internal) else root
    have = set()
    for dirpath, _, files in os.walk(root):
        for fn in files:
            if fn.lower().endswith(".dll"):
                have.add(fn.lower())

    missing = collections.Counter()
    refs = collections.defaultdict(set)
    n_bin = 0
    for dirpath, _, files in os.walk(scan_root):
        for fn in files:
            if not fn.lower().endswith((".pyd", ".dll")):
                continue
            n_bin += 1
            try:
                deps = read_imports(os.path.join(dirpath, fn))
            except Exception:
                continue
            for dep in deps:
                dl = dep.lower()
                if dl in SYS or dl.startswith("api-ms-win-") or dl in have:
                    continue
                missing[dep] += 1
                refs[dep].add(fn)

    print(f"扫描目录 : {scan_root}")
    print(f"二进制数 : {n_bin}")
    print(f"包内 DLL : {len(have)}")
    if not missing:
        print("\n外部依赖：无缺失，全新机器可直接运行")
        return 0

    print(f"\n外部缺失：{len(missing)} 项")
    for dep, cnt in missing.most_common():
        hint = HINT.get(dep.lower(), "未知来源，需确认")
        print(f"  {dep:<34} 被 {cnt} 个文件引用   补法: {hint}")
        print(f"      例: {sorted(refs[dep])[:3]}")
    return 1


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "dist/ESEzvizAssist"
    sys.exit(check(target))
