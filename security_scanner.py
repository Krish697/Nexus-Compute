"""
NexusCompute — Security Scanner
Static analysis module that scans uploaded Python scripts for dangerous patterns
before allowing them to be distributed to worker nodes.

Runs on the Master Server as a guardrail — no untrusted code reaches workers
without passing this scan.
"""

import re
import ast
import logging

logging.basicConfig(level=logging.INFO, format="[SecurityScanner] %(message)s")
log = logging.getLogger("security_scanner")

# ──────────────────────────────────────────────
# Dangerous Pattern Definitions
# ──────────────────────────────────────────────

# Critical: immediate rejection
CRITICAL_PATTERNS = [
    # System command execution
    (r'\bos\.system\s*\(', "os.system() — arbitrary command execution"),
    (r'\bos\.popen\s*\(', "os.popen() — arbitrary command execution"),
    (r'\bos\.exec\w*\s*\(', "os.exec*() — process replacement"),
    (r'\bsubprocess\.\w+\s*\(', "subprocess — arbitrary command execution"),
    (r'\bcommands\.\w+\s*\(', "commands module — shell execution"),

    # Code injection
    (r'\beval\s*\(', "eval() — arbitrary code execution"),
    (r'\bexec\s*\(', "exec() — arbitrary code execution"),
    (r'\bcompile\s*\(', "compile() — dynamic code compilation"),
    (r'\b__import__\s*\(', "__import__() — dynamic module import"),

    # File system attacks
    (r'\bshutil\.rmtree\s*\(', "shutil.rmtree() — recursive directory deletion"),
    (r'\bos\.remove\s*\(', "os.remove() — file deletion"),
    (r'\bos\.unlink\s*\(', "os.unlink() — file deletion"),
    (r'\bos\.rmdir\s*\(', "os.rmdir() — directory deletion"),
    (r'\bos\.rename\s*\(', "os.rename() — file renaming"),

    # Docker escape
    (r'\bdocker\.from_env\s*\(', "docker.from_env() — Docker socket access"),
    (r'--privileged', "--privileged — Docker privilege escalation"),
    (r'mount.*[\"\']/', "mount / — root filesystem mount attempt"),
    (r'/var/run/docker\.sock', "Docker socket access attempt"),

    # Network abuse
    (r'\bctypes\b', "ctypes — native code execution"),
    (r'\bsocket\.socket\s*\(', "Raw socket creation"),
]

# Warning: flagged but allowed with reduced score
WARNING_PATTERNS = [
    (r'\bopen\s*\([^)]*[\"\']/etc/', "Writing to /etc/ — system config access"),
    (r'\bopen\s*\([^)]*[\"\']/root/', "Accessing /root/ — root home directory"),
    (r'\bopen\s*\([^)]*[\"\']/sys/', "Accessing /sys/ — kernel interface"),
    (r'\bopen\s*\([^)]*[\"\']/proc/', "Accessing /proc/ — process info"),
    (r'\bos\.environ\b', "os.environ — environment variable access"),
    (r'\bos\.chmod\s*\(', "os.chmod() — permission modification"),
    (r'\bos\.chown\s*\(', "os.chown() — ownership modification"),
    (r'\bpickle\.loads?\s*\(', "pickle.load() — deserialization (potential RCE)"),
    (r'\burllib\b', "urllib — external network requests"),
    (r'\bhttp\.client\b', "http.client — external network requests"),
    (r'\bsocket\b', "socket module imported"),
    (r'\bparamiko\b', "paramiko — SSH access"),
    (r'\bftplib\b', "ftplib — FTP access"),
    (r'\btelnetlib\b', "telnetlib — Telnet access"),
]

# Allowed imports (whitelist for ML tasks)
ALLOWED_IMPORTS = {
    "pandas", "numpy", "sklearn", "scikit-learn",
    "scipy", "matplotlib", "seaborn", "plotly",
    "torch", "tensorflow", "keras", "xgboost", "lightgbm",
    "csv", "json", "math", "statistics", "collections",
    "itertools", "functools", "operator", "copy",
    "datetime", "time", "re", "string", "io",
    "os",       # Limited — we scan for dangerous os.* calls
    "sys",      # Limited
    "logging",
    "requests",  # Allowed for communicating results back to Master
    "typing", "dataclasses", "abc", "enum",
}


# ──────────────────────────────────────────────
# Scanner Class
# ──────────────────────────────────────────────

class SecurityScanner:
    """
    Scans a Python script for dangerous patterns using regex and AST analysis.

    Returns a report dict:
    {
        "safe": bool,
        "score": 0-100,          # 100 = perfectly safe
        "critical": [...],       # Critical violations (auto-reject)
        "warnings": [...],       # Warnings (reduce score)
        "imports": [...],        # All imports found
        "unknown_imports": [...], # Imports not in whitelist
        "lines_of_code": int,
    }
    """

    def __init__(self):
        self.critical_patterns = [
            (re.compile(p, re.IGNORECASE), desc)
            for p, desc in CRITICAL_PATTERNS
        ]
        self.warning_patterns = [
            (re.compile(p, re.IGNORECASE), desc)
            for p, desc in WARNING_PATTERNS
        ]

    def scan_file(self, filepath):
        """Scan a Python file and return a security report."""
        try:
            with open(filepath, "r", encoding="utf-8", errors="replace") as f:
                code = f.read()
            return self.scan_code(code)
        except Exception as e:
            log.error(f"Error reading file {filepath}: {e}")
            return {
                "safe": False,
                "score": 0,
                "critical": [f"Could not read file: {e}"],
                "warnings": [],
                "imports": [],
                "unknown_imports": [],
                "lines_of_code": 0,
                "error": str(e),
            }

    def scan_code(self, code):
        """Scan Python source code string and return a security report."""
        lines = code.split("\n")
        loc = len([l for l in lines if l.strip() and not l.strip().startswith("#")])

        critical_violations = []
        warning_violations = []
        imports_found = []
        unknown_imports = []

        # ── Phase 1: Regex Pattern Matching ──
        for line_num, line in enumerate(lines, 1):
            stripped = line.strip()

            # Skip comments
            if stripped.startswith("#"):
                continue

            # Check critical patterns
            for pattern, desc in self.critical_patterns:
                if pattern.search(stripped):
                    critical_violations.append({
                        "line": line_num,
                        "code": stripped[:120],
                        "violation": desc,
                        "severity": "critical",
                    })

            # Check warning patterns
            for pattern, desc in self.warning_patterns:
                if pattern.search(stripped):
                    warning_violations.append({
                        "line": line_num,
                        "code": stripped[:120],
                        "violation": desc,
                        "severity": "warning",
                    })

        # ── Phase 2: AST Import Analysis ──
        try:
            tree = ast.parse(code)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        mod = alias.name.split(".")[0]
                        imports_found.append(mod)
                        if mod not in ALLOWED_IMPORTS:
                            unknown_imports.append(mod)

                elif isinstance(node, ast.ImportFrom):
                    if node.module:
                        mod = node.module.split(".")[0]
                        imports_found.append(mod)
                        if mod not in ALLOWED_IMPORTS:
                            unknown_imports.append(mod)
        except SyntaxError as e:
            warning_violations.append({
                "line": e.lineno or 0,
                "code": str(e),
                "violation": "Syntax error in script — may not execute properly",
                "severity": "warning",
            })

        # ── Phase 3: Scoring ──
        score = 100

        # Critical violations: -30 each, mark unsafe
        score -= len(critical_violations) * 30

        # Warnings: -5 each
        score -= len(warning_violations) * 5

        # Unknown imports: -3 each
        score -= len(unknown_imports) * 3

        score = max(0, min(100, score))
        is_safe = len(critical_violations) == 0 and score >= 40

        # Deduplicate
        imports_found = sorted(set(imports_found))
        unknown_imports = sorted(set(unknown_imports))

        report = {
            "safe": is_safe,
            "score": score,
            "critical": critical_violations,
            "warnings": warning_violations,
            "imports": imports_found,
            "unknown_imports": unknown_imports,
            "lines_of_code": loc,
        }

        # Log summary
        status = "✅ SAFE" if is_safe else "❌ BLOCKED"
        log.info(
            f"{status} — Score: {score}/100, "
            f"Critical: {len(critical_violations)}, "
            f"Warnings: {len(warning_violations)}, "
            f"LOC: {loc}"
        )

        return report


# ──────────────────────────────────────────────
# Module-level convenience function
# ──────────────────────────────────────────────

_scanner = SecurityScanner()


def scan_script(filepath):
    """Scan a Python script file. Returns security report dict."""
    return _scanner.scan_file(filepath)


def scan_code(code):
    """Scan Python code string. Returns security report dict."""
    return _scanner.scan_code(code)


# ──────────────────────────────────────────────
# CLI for testing
# ──────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    import json as _json

    if len(sys.argv) < 2:
        print("Usage: python security_scanner.py <script.py>")
        sys.exit(1)

    report = scan_script(sys.argv[1])
    print(_json.dumps(report, indent=2))
