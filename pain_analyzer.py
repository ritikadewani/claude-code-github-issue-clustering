#!/usr/bin/env python3
"""
Claude Code Pain Point Analyzer v2

Analyzes GitHub issues from anthropics/claude-code to identify user pain points,
cluster them by root cause, score severity, detect trends, and generate actionable recommendations.

Improvements in v2:
- Content-based clustering using actual issue text, not just labels
- Extracts real error patterns and phrases for root cause detection
- Proper trend comparison (recent 7 days vs prior 7 days)
- Pain velocity metric (issues per day per cluster)
- Better cluster naming from extracted themes
"""

import json
import re
import os
from collections import defaultdict, Counter
from datetime import datetime, timedelta
from typing import Optional, Union, List, Dict, Any, Set, Tuple
from urllib.request import urlopen, Request
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
import math

# Configuration
REPO_OWNER = "anthropics"
REPO_NAME = "claude-code"
DAYS_TO_FETCH = 14
GITHUB_API_BASE = "https://api.github.com"

# Keywords for severity detection
CRITICAL_KEYWORDS = [
    "critical", "blocking", "blocker", "urgent", "emergency", "broken",
    "crash", "crashes", "crashing", "unusable", "regression", "data loss",
    "security", "vulnerability", "exploit", "production", "down", "outage",
    "panic", "fatal", "corrupt"
]

# Team ownership mapping based on content patterns
TEAM_PATTERNS = {
    "MCP/Integration Team": ["mcp", "model context protocol", "tool server", "stdio", "sse"],
    "Core Runtime Team": ["panic", "crash", "memory", "process", "runtime", "core"],
    "CLI Experience Team": ["cli", "terminal", "prompt", "input", "output", "display", "statusline"],
    "Auth/Security Team": ["auth", "login", "token", "api key", "credential", "oauth", "permission"],
    "Platform Team (Windows)": ["windows", "cmd", "powershell", "wsl", "drive:", "backslash"],
    "Platform Team (Linux)": ["linux", "ubuntu", "debian", "apt", "systemd"],
    "Platform Team (macOS)": ["macos", "darwin", "brew", "keychain"],
    "API Team": ["api", "endpoint", "rate limit", "quota", "request", "response"],
    "Performance Team": ["slow", "performance", "latency", "memory leak", "cpu"],
    "Documentation Team": ["docs", "documentation", "readme", "example"],
    "DevEx/Installation Team": ["install", "setup", "npm", "package", "dependency"],
}

# Stop words for clustering
STOP_WORDS = {
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "do", "does", "did", "will", "would", "could",
    "should", "may", "might", "must", "shall", "can", "need", "dare",
    "ought", "used", "to", "of", "in", "for", "on", "with", "at", "by",
    "from", "as", "into", "through", "during", "before", "after", "above",
    "below", "between", "under", "again", "further", "then", "once", "here",
    "there", "when", "where", "why", "how", "all", "each", "few", "more",
    "most", "other", "some", "such", "no", "nor", "not", "only", "own",
    "same", "so", "than", "too", "very", "just", "and", "but", "if", "or",
    "because", "until", "while", "although", "though", "after", "before",
    "this", "that", "these", "those", "i", "me", "my", "myself", "we",
    "our", "you", "your", "he", "him", "his", "she", "her", "it", "its",
    "they", "them", "their", "what", "which", "who", "whom", "when",
    "claude", "code", "issue", "bug", "feature", "request", "using", "use",
    "work", "working", "works", "doesn", "doesn't", "don", "don't", "get",
    "getting", "got", "want", "like", "also", "still", "even", "actually",
    "really", "think", "see", "seem", "seems", "try", "trying", "tried",
    "make", "made", "new", "way", "something", "anything", "everything",
}


def github_request(endpoint: str, params: Optional[dict] = None) -> Union[dict, list]:
    """Make a request to the GitHub API."""
    url = f"{GITHUB_API_BASE}{endpoint}"
    if params:
        url = f"{url}?{urlencode(params)}"

    headers = {
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "Claude-Code-Pain-Analyzer"
    }

    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"token {token}"

    request = Request(url, headers=headers)

    try:
        with urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode())
    except HTTPError as e:
        if e.code == 403:
            print(f"Rate limited. Consider setting GITHUB_TOKEN environment variable.")
        raise
    except URLError as e:
        print(f"Network error: {e}")
        raise


def fetch_issues(days: int = DAYS_TO_FETCH) -> List[Dict]:
    """Fetch issues from the repository from the last N days."""
    since_date = (datetime.utcnow() - timedelta(days=days)).isoformat() + "Z"
    cutoff_date = datetime.utcnow() - timedelta(days=days)

    all_issues = []
    page = 1
    per_page = 100

    print(f"Fetching issues from {REPO_OWNER}/{REPO_NAME} since {since_date[:10]}...")

    while True:
        params = {
            "state": "all",
            "since": since_date,
            "per_page": per_page,
            "page": page,
            "sort": "created",
            "direction": "desc"
        }

        issues = github_request(f"/repos/{REPO_OWNER}/{REPO_NAME}/issues", params)

        if not issues:
            break

        # Filter out pull requests
        issues = [i for i in issues if "pull_request" not in i]

        # Filter by CREATION date (since param filters by update date)
        for issue in issues:
            created_at = datetime.fromisoformat(issue["created_at"].replace("Z", "+00:00")).replace(tzinfo=None)
            if created_at >= cutoff_date:
                all_issues.append(issue)

        if len(issues) < per_page:
            break

        page += 1
        print(f"  Fetched page {page-1}, {len(all_issues)} issues so far...")

    print(f"  Total: {len(all_issues)} issues fetched (filtered to creation date)")
    return all_issues


def extract_tokens(text: str) -> List[str]:
    """Extract meaningful tokens from text."""
    # Lowercase and split on non-alphanumeric
    text = text.lower()
    tokens = re.findall(r'[a-z0-9_\-]+', text)
    # Filter stop words and short tokens
    tokens = [t for t in tokens if t not in STOP_WORDS and len(t) >= 3]
    return tokens


def extract_ngrams(tokens: List[str], n: int = 2) -> List[str]:
    """Extract n-grams from token list."""
    if len(tokens) < n:
        return []
    return [" ".join(tokens[i:i+n]) for i in range(len(tokens) - n + 1)]


def extract_error_patterns(text: str) -> List[str]:
    """Extract error messages and technical patterns from text."""
    patterns = []

    # Error codes (ENOENT, ECONNREFUSED, etc.)
    error_codes = re.findall(r'\b[A-Z]{2,}[A-Z_]*[A-Z]\b', text)
    patterns.extend([e.lower() for e in error_codes if len(e) >= 4])

    # Panic messages
    panic_matches = re.findall(r'panic[:\s]+([^\n.]+)', text, re.IGNORECASE)
    patterns.extend([f"panic: {m[:50].strip().lower()}" for m in panic_matches])

    # Error messages in quotes or after "error:"
    error_msgs = re.findall(r'error[:\s]+["\']?([^"\'\n]{10,60})', text, re.IGNORECASE)
    patterns.extend([f"error: {m.strip().lower()}" for m in error_msgs[:3]])

    # Stack trace indicators
    if re.search(r'at\s+\w+\s*\([^)]+:\d+:\d+\)', text):
        patterns.append("has_stack_trace")

    # File paths that might indicate problem areas
    paths = re.findall(r'[/\\][\w\-./\\]+\.(ts|js|rs|go|py)', text)
    patterns.extend([p.split('/')[-1].split('\\')[-1] for p in paths[:3]])

    return patterns


def extract_key_phrases(text: str) -> List[str]:
    """Extract key technical phrases that indicate the problem domain."""
    text_lower = text.lower()
    phrases = []

    # Technical phrase patterns - more specific to avoid over-matching
    phrase_patterns = [
        # Very specific patterns that indicate clear problem domains
        (r'utf-?8|unicode|multibyte|character\s*boundar|korean|chinese|japanese|non-?ascii|byte\s*index|grapheme', 'utf8_encoding'),
        (r'permission\s*(prompt|dialog|denied|ask|request)|prompt.*permission', 'permission_prompts'),
        (r'hook.*(not|fail|error|miss|broken)|post.*hook|pre.*hook', 'hooks_system'),
        (r'mcp.*(server|fail|error|connect|crash)|server.*mcp', 'mcp_issues'),
        (r'windows.*(path|cmd|powershell|shell|fail)|wsl|backslash', 'windows_platform'),
        (r'(panic|abort|segfault|fatal\s*error|thread.*panic)', 'panics'),
        (r'(crash|killed|terminated\s*unexpect)', 'crashes'),
        (r'(hang|freeze|stuck|unresponsive|infinite\s*loop|deadlock)', 'hangs'),
        (r'(install|setup).*(fail|error|issue)|npm\s*(error|fail)|brew.*(error|fail)', 'installation'),
        (r'(config|settings|\.claude).*(not|miss|invalid|fail|error)', 'configuration'),
        (r'(api\s*key|token|auth).*(invalid|expire|fail|error|miss)', 'authentication'),
        (r'session.*(lost|miss|fail|resume)|resume.*fail', 'session_issues'),
        (r'(memory\s*leak|oom|out\s*of\s*memory|heap\s*overflow)', 'memory_issues'),
        (r'(statusline|status\s*line|status\s*bar)', 'statusline'),
        (r'(terminal|display|render).*(break|bug|issue|fail)', 'terminal_rendering'),
        (r'(tool|glob|grep|read|write|edit|bash)\s*tool', 'tool_behavior'),
    ]

    for pattern, label in phrase_patterns:
        if re.search(pattern, text_lower):
            phrases.append(label)

    return phrases


def compute_issue_signature(issue: Dict) -> Dict:
    """Compute a rich signature for an issue for clustering."""
    title = issue.get("title", "")
    body = issue.get("body", "") or ""
    labels = [l["name"].lower() for l in issue.get("labels", [])]

    combined = f"{title} {body}"

    # Extract various features
    tokens = extract_tokens(combined)
    bigrams = extract_ngrams(tokens, 2)
    error_patterns = extract_error_patterns(combined)
    key_phrases = extract_key_phrases(combined)

    # Count token frequencies
    token_freq = Counter(tokens)
    bigram_freq = Counter(bigrams)

    # Identify the most distinctive terms (appear 2+ times or are technical)
    technical_terms = []
    for token, count in token_freq.most_common(20):
        if count >= 2 or re.match(r'^[a-z]+[0-9_\-]+|^[a-z]{2,}error$|^[a-z]+exception$', token):
            technical_terms.append(token)

    return {
        "issue": issue,
        "title": title.lower(),
        "tokens": set(tokens),
        "bigrams": set(bigrams),
        "top_tokens": token_freq.most_common(15),
        "top_bigrams": bigram_freq.most_common(10),
        "error_patterns": error_patterns,
        "key_phrases": key_phrases,
        "technical_terms": technical_terms,
        "labels": labels,
    }


def compute_signature_similarity(sig1: Dict, sig2: Dict) -> float:
    """Compute similarity between two issue signatures."""
    score = 0.0

    phrases1 = set(sig1["key_phrases"])
    phrases2 = set(sig2["key_phrases"])

    # STRICT RULE: Issues without any key phrases should NOT cluster together
    # They go to individual "Miscellaneous" clusters
    if not phrases1 and not phrases2:
        # Only cluster by very strong term/error overlap
        errors1 = set(sig1["error_patterns"])
        errors2 = set(sig2["error_patterns"])
        if errors1 and errors2 and len(errors1 & errors2) >= 2:
            return 0.4
        return 0.0  # Don't cluster unclassified issues together

    # If both have phrases, they must share at least one
    if phrases1 and phrases2:
        phrase_overlap = len(phrases1 & phrases2)
        if phrase_overlap > 0:
            score += 0.5 * (phrase_overlap / max(len(phrases1), len(phrases2)))
        else:
            # Different problem domains - don't cluster
            return 0.0
    elif phrases1 or phrases2:
        # One has phrases, other doesn't - lower threshold for clustering
        # Only cluster if strong error/term overlap
        errors1 = set(sig1["error_patterns"])
        errors2 = set(sig2["error_patterns"])
        if errors1 and errors2 and len(errors1 & errors2) >= 1:
            score += 0.25
        else:
            return 0.0

    # Error patterns overlap (high weight - specific errors)
    errors1 = set(sig1["error_patterns"])
    errors2 = set(sig2["error_patterns"])
    if errors1 and errors2:
        overlap = len(errors1 & errors2)
        if overlap > 0:
            score += 0.2 * (overlap / max(len(errors1), len(errors2)))

    # Technical terms overlap (must have multiple terms in common)
    terms1 = set(sig1["technical_terms"])
    terms2 = set(sig2["technical_terms"])
    if terms1 and terms2:
        overlap = len(terms1 & terms2)
        if overlap >= 3:  # Require at least 3 common terms
            score += 0.15 * min(overlap / 5, 1.0)

    # Bigram overlap (catches phrases like "permission denied", "utf-8 error")
    bigrams1 = sig1["bigrams"]
    bigrams2 = sig2["bigrams"]
    if bigrams1 and bigrams2:
        overlap = len(bigrams1 & bigrams2)
        if overlap >= 3:  # Require at least 3 common bigrams
            score += 0.1 * min(overlap / 5, 1.0)

    return min(score, 1.0)


def generate_cluster_name(signatures: List[Dict]) -> str:
    """Generate a descriptive cluster name from member signatures."""
    # Aggregate key phrases
    phrase_counts = Counter()
    for sig in signatures:
        phrase_counts.update(sig["key_phrases"])

    # Aggregate technical terms
    term_counts = Counter()
    for sig in signatures:
        term_counts.update(sig["technical_terms"])

    # Aggregate bigrams
    bigram_counts = Counter()
    for sig in signatures:
        bigram_counts.update(sig["bigrams"])

    # Map key phrases to readable names
    phrase_names = {
        "utf8_encoding": "Unicode/UTF-8 String Handling",
        "permission_prompts": "Permission Prompts",
        "hooks_system": "Hooks System",
        "mcp_issues": "MCP Server Integration",
        "windows_platform": "Windows Platform",
        "panics": "Panics & Crashes",
        "crashes": "Crashes",
        "hangs": "Hangs & Freezes",
        "installation": "Installation Issues",
        "configuration": "Configuration",
        "authentication": "Authentication & API Keys",
        "session_issues": "Session Management",
        "memory_issues": "Memory Issues",
        "statusline": "Status Line",
        "terminal_rendering": "Terminal Rendering",
        "tool_behavior": "Tool Behavior",
    }

    # Try to use the most common key phrase
    if phrase_counts:
        top_phrase = phrase_counts.most_common(1)[0][0]
        if top_phrase in phrase_names:
            return phrase_names[top_phrase]

    # Fall back to most common technical terms (filter for meaningful ones)
    meaningful_terms = ["error", "bug", "fail", "crash", "hook", "mcp", "api", "auth",
                        "token", "config", "install", "session", "permission", "window",
                        "linux", "macos", "terminal", "cli", "tool", "file", "path"]
    if term_counts:
        top_terms = [t for t, c in term_counts.most_common(10)
                     if len(t) > 3 and (t in meaningful_terms or c >= 2)]
        if top_terms:
            return top_terms[0].title() + " Related Issues"

    # Fall back to analyzing titles directly
    all_titles = " ".join(sig["title"] for sig in signatures).lower()

    # Extract key nouns from titles
    title_patterns = [
        (r'\bbug\b', "Bug Reports"),
        (r'\bfeature\b', "Feature Requests"),
        (r'\bdocs?\b', "Documentation"),
        (r'\berror\b', "Errors"),
        (r'\bcrash\b', "Crashes"),
    ]
    for pattern, name in title_patterns:
        if re.search(pattern, all_titles):
            return name

    return "Miscellaneous Issues"


def extract_root_cause(signatures: List[Dict]) -> str:
    """Extract a specific root cause from cluster signatures."""
    # Aggregate error patterns with counts
    error_counts = Counter()
    for sig in signatures:
        error_counts.update(sig["error_patterns"])

    # Aggregate key phrases
    phrase_counts = Counter()
    for sig in signatures:
        phrase_counts.update(sig["key_phrases"])

    # Look for specific error patterns
    causes = []

    # Check for panic patterns
    panic_patterns = [e for e in error_counts if e.startswith("panic:")]
    if panic_patterns:
        most_common_panic = max(panic_patterns, key=lambda x: error_counts[x])
        causes.append(most_common_panic)

    # Check for error patterns
    error_patterns = [e for e in error_counts if e.startswith("error:")]
    if error_patterns:
        most_common_error = max(error_patterns, key=lambda x: error_counts[x])
        causes.append(most_common_error)

    # Infer from key phrases
    top_phrase = phrase_counts.most_common(1)[0][0] if phrase_counts else None

    phrase_causes = {
        "utf8_encoding": "String operations not respecting UTF-8 character boundaries - slicing at byte offsets instead of character offsets",
        "permission_prompts": "Permission prompts appearing unexpectedly or not respecting saved preferences",
        "hooks_system": "Hook execution failing - likely shell compatibility or missing environment variables",
        "mcp_issues": "MCP server communication issues - connection handling, protocol errors, or timeout handling",
        "windows_platform": "Windows-specific issues - path separators, shell commands, or line endings",
        "panics": "Unhandled panics in core code paths - likely unsafe operations or assertion failures",
        "crashes": "Unhandled exceptions causing process termination",
        "hangs": "Deadlocks or infinite loops in processing pipelines",
        "installation": "Package installation or dependency resolution failures",
        "configuration": "Configuration file parsing errors or missing/invalid settings",
        "authentication": "API key validation, token expiration, or credential storage issues",
        "session_issues": "Session state not persisting correctly across restarts",
        "memory_issues": "Memory not being released - possible leaks in long-running sessions",
        "statusline": "Status line display or update issues",
        "terminal_rendering": "Terminal display corruption or rendering failures",
        "tool_behavior": "Built-in tool not behaving as documented or expected",
    }

    if top_phrase and top_phrase in phrase_causes:
        causes.insert(0, phrase_causes[top_phrase])

    # Combine causes
    if causes:
        return "; ".join(causes[:2])

    # Analyze titles for common patterns
    titles = [sig["title"] for sig in signatures]
    title_text = " ".join(titles)

    if "not" in title_text and ("work" in title_text or "show" in title_text):
        return "Feature not functioning as expected - needs investigation of affected code path"

    return "Requires investigation - no clear pattern detected from issue content"


def infer_team_ownership(signatures: List[Dict], cluster_name: str) -> str:
    """Infer team ownership based on content analysis."""
    # Aggregate all text for pattern matching
    all_text = ""
    for sig in signatures:
        all_text += sig["title"] + " " + " ".join(sig["technical_terms"]) + " "
    all_text = all_text.lower()

    # Score each team based on pattern matches
    team_scores = defaultdict(int)
    for team, patterns in TEAM_PATTERNS.items():
        for pattern in patterns:
            if pattern in all_text:
                team_scores[team] += 1

    # Check cluster name for hints
    name_lower = cluster_name.lower()
    if "windows" in name_lower:
        team_scores["Platform Team (Windows)"] += 3
    if "mcp" in name_lower:
        team_scores["MCP/Integration Team"] += 3
    if "utf" in name_lower or "unicode" in name_lower:
        team_scores["Core Runtime Team"] += 3
    if "permission" in name_lower:
        team_scores["CLI Experience Team"] += 2
    if "hook" in name_lower:
        team_scores["Core Runtime Team"] += 2
    if "install" in name_lower:
        team_scores["DevEx/Installation Team"] += 3

    if team_scores:
        return max(team_scores, key=team_scores.get)

    return "Core Runtime Team"


def cluster_issues(issues: List[Dict], similarity_threshold: float = 0.35) -> List[Dict]:
    """Cluster issues by content similarity."""
    if not issues:
        return []

    print(f"  Computing signatures for {len(issues)} issues...")

    # Compute signatures for all issues
    signatures = [compute_issue_signature(issue) for issue in issues]

    # Cluster using single-linkage with merging
    clusters = []
    assigned = [False] * len(signatures)

    print(f"  Clustering with similarity threshold {similarity_threshold}...")

    for i, sig in enumerate(signatures):
        if assigned[i]:
            continue

        # Start a new cluster with this issue
        cluster_members = [sig]
        assigned[i] = True

        # Find all similar issues
        for j, other_sig in enumerate(signatures):
            if assigned[j]:
                continue

            # Check similarity against all cluster members
            max_similarity = 0
            for member in cluster_members:
                similarity = compute_signature_similarity(other_sig, member)
                max_similarity = max(max_similarity, similarity)

            if max_similarity >= similarity_threshold:
                cluster_members.append(other_sig)
                assigned[j] = True

        clusters.append({
            "signatures": cluster_members,
            "issues": [m["issue"] for m in cluster_members],
        })

    # Merge clusters with similar names/themes
    clusters = merge_similar_clusters(clusters)

    # Enrich clusters with metadata
    for cluster in clusters:
        cluster["name"] = generate_cluster_name(cluster["signatures"])
        cluster["root_cause"] = extract_root_cause(cluster["signatures"])
        cluster["team"] = infer_team_ownership(cluster["signatures"], cluster["name"])

    # Second pass: merge clusters with same name
    clusters = merge_by_name(clusters)

    print(f"  Found {len(clusters)} distinct clusters")
    return clusters


def merge_similar_clusters(clusters: List[Dict]) -> List[Dict]:
    """Merge clusters only if they have the SAME dominant key phrase."""
    if len(clusters) <= 1:
        return clusters

    merged = []
    used = [False] * len(clusters)

    for i, cluster in enumerate(clusters):
        if used[i]:
            continue

        # Get the dominant key phrase for this cluster
        phrases_i = Counter()
        for sig in cluster["signatures"]:
            phrases_i.update(sig["key_phrases"])

        dominant_i = phrases_i.most_common(1)[0][0] if phrases_i else None

        merged_cluster = {
            "signatures": list(cluster["signatures"]),
            "issues": list(cluster["issues"]),
        }
        used[i] = True

        # Only merge clusters with the SAME dominant key phrase
        if dominant_i:
            for j, other in enumerate(clusters):
                if used[j] or i == j:
                    continue

                phrases_j = Counter()
                for sig in other["signatures"]:
                    phrases_j.update(sig["key_phrases"])

                dominant_j = phrases_j.most_common(1)[0][0] if phrases_j else None

                # Merge only if same dominant phrase
                if dominant_j and dominant_i == dominant_j:
                    merged_cluster["signatures"].extend(other["signatures"])
                    merged_cluster["issues"].extend(other["issues"])
                    used[j] = True

        merged.append(merged_cluster)

    return merged


def merge_by_name(clusters: List[Dict]) -> List[Dict]:
    """Merge clusters that ended up with the same name."""
    name_to_cluster = {}

    for cluster in clusters:
        name = cluster["name"]
        if name in name_to_cluster:
            # Merge into existing
            existing = name_to_cluster[name]
            existing["signatures"].extend(cluster["signatures"])
            existing["issues"].extend(cluster["issues"])
            # Update root cause if the merged cluster has more info
            if len(cluster["issues"]) > len(existing["issues"]) // 2:
                existing["root_cause"] = extract_root_cause(existing["signatures"])
        else:
            name_to_cluster[name] = cluster

    return list(name_to_cluster.values())


def calculate_severity_score(cluster: Dict, now: datetime) -> Dict:
    """Calculate a pain severity score for a cluster."""
    issues = cluster["issues"]

    if not issues:
        return {"total": 0, "breakdown": {}}

    issue_count = len(issues)

    # Base score: number of issues
    # 1 issue = 5, 2 issues = 15, 3 issues = 22, 5 issues = 32, 10 issues = 46, 20+ issues = 50
    if issue_count == 1:
        issue_score = 5
    elif issue_count == 2:
        issue_score = 15
    else:
        issue_score = min(int(15 * math.log2(issue_count + 1)), 50)

    # Comment score: total comments indicate discussion/frustration
    total_comments = sum(issue.get("comments", 0) for issue in issues)
    # Scale by issue count to avoid penalizing small clusters
    avg_comments = total_comments / issue_count if issue_count > 0 else 0
    comment_score = min(int(avg_comments * 5) + (total_comments // 5), 30)

    # Critical keyword score
    critical_count = 0
    for issue in issues:
        text = f"{issue.get('title', '')} {issue.get('body', '')}".lower()
        for keyword in CRITICAL_KEYWORDS:
            if keyword in text:
                critical_count += 1
                break
    # Scale by ratio of critical issues
    critical_ratio = critical_count / issue_count if issue_count > 0 else 0
    critical_score = min(int(critical_ratio * 20) + (critical_count * 3), 30)

    # Velocity score: recent activity
    recent_activity_score = 0
    for issue in issues:
        updated_at = datetime.fromisoformat(issue["updated_at"].replace("Z", "+00:00")).replace(tzinfo=None)
        days_since_update = (now - updated_at).days
        if days_since_update <= 1:
            recent_activity_score += 4
        elif days_since_update <= 3:
            recent_activity_score += 2
        elif days_since_update <= 7:
            recent_activity_score += 1
    velocity_score = min(recent_activity_score, 25)

    # Open issue ratio (more open = more painful)
    open_issues = sum(1 for i in issues if i.get("state") == "open")
    open_ratio = open_issues / issue_count if issue_count > 0 else 0
    open_score = int(open_ratio * 20)

    total_score = issue_score + comment_score + critical_score + velocity_score + open_score

    return {
        "total": total_score,
        "breakdown": {
            "issue_volume": issue_score,
            "discussion_activity": comment_score,
            "critical_signals": critical_score,
            "recent_activity": velocity_score,
            "unresolved_ratio": open_score,
        }
    }


def calculate_velocity(cluster: Dict, now: datetime) -> Dict:
    """Calculate pain velocity metrics for a cluster."""
    issues = cluster["issues"]

    if not issues:
        return {"daily_rate": 0, "weekly_trend": "stable", "acceleration": 0}

    # Parse creation dates
    dated_issues = []
    for issue in issues:
        created_at = datetime.fromisoformat(issue["created_at"].replace("Z", "+00:00")).replace(tzinfo=None)
        dated_issues.append((created_at, issue))

    # Count issues by day
    day_counts = defaultdict(int)
    for created_at, _ in dated_issues:
        day_key = created_at.strftime("%Y-%m-%d")
        day_counts[day_key] += 1

    # Calculate daily rate
    days_with_issues = len(day_counts)
    total_days = DAYS_TO_FETCH
    daily_rate = len(issues) / total_days

    # Compare recent week vs prior week
    week_ago = now - timedelta(days=7)
    recent_count = sum(1 for dt, _ in dated_issues if dt >= week_ago)
    prior_count = len(issues) - recent_count

    if prior_count > 0:
        acceleration = (recent_count - prior_count) / prior_count
    elif recent_count > 0:
        acceleration = 1.0  # All issues are new this week
    else:
        acceleration = 0

    if acceleration > 0.2:
        weekly_trend = "accelerating"
    elif acceleration < -0.2:
        weekly_trend = "decelerating"
    else:
        weekly_trend = "stable"

    return {
        "daily_rate": round(daily_rate, 2),
        "weekly_trend": weekly_trend,
        "acceleration": round(acceleration, 2),
        "recent_week": recent_count,
        "prior_week": prior_count,
    }


def detect_trends(clusters: List[Dict], now: datetime) -> Dict:
    """Detect trends by comparing this week vs last week."""
    week_ago = now - timedelta(days=7)

    trends = {
        "trending_up": [],
        "trending_down": [],
        "new_this_week": [],
        "stable": [],
    }

    for cluster in clusters:
        velocity = cluster.get("velocity", {})
        recent = velocity.get("recent_week", 0)
        prior = velocity.get("prior_week", 0)
        acceleration = velocity.get("acceleration", 0)

        trend_data = {
            "name": cluster["name"],
            "recent_week": recent,
            "prior_week": prior,
            "total": len(cluster["issues"]),
            "severity": cluster.get("severity", {}).get("total", 0),
        }

        if prior == 0 and recent > 0:
            trend_data["change"] = "new"
            trends["new_this_week"].append(trend_data)
        elif acceleration > 0.25:
            trend_data["change_pct"] = int(acceleration * 100)
            trends["trending_up"].append(trend_data)
        elif acceleration < -0.25:
            trend_data["change_pct"] = int(abs(acceleration) * 100)
            trends["trending_down"].append(trend_data)
        else:
            trends["stable"].append(trend_data)

    # Sort by magnitude
    trends["trending_up"].sort(key=lambda x: x.get("change_pct", 0), reverse=True)
    trends["trending_down"].sort(key=lambda x: x.get("change_pct", 0), reverse=True)
    trends["new_this_week"].sort(key=lambda x: x["recent_week"], reverse=True)

    return trends


def generate_priority(score: int, velocity: Dict) -> str:
    """Generate a priority recommendation based on score and velocity."""
    acceleration = velocity.get("acceleration", 0)
    trend = velocity.get("weekly_trend", "stable")

    # Boost priority if accelerating
    effective_score = score
    if trend == "accelerating":
        effective_score += 15

    if effective_score >= 70:
        return "P0 - Critical"
    elif effective_score >= 50:
        return "P1 - High"
    elif effective_score >= 30:
        return "P2 - Medium"
    else:
        return "P3 - Low"


def generate_action_items(cluster: Dict) -> List[str]:
    """Generate specific action items based on cluster content."""
    actions = []

    # Analyze key phrases
    phrase_counts = Counter()
    for sig in cluster.get("signatures", []):
        phrase_counts.update(sig["key_phrases"])

    top_phrases = [p for p, _ in phrase_counts.most_common(3)]

    phrase_actions = {
        "utf8_encoding": [
            "Audit all string slicing operations to use character boundaries, not byte offsets",
            "Add test cases with Korean/Chinese/emoji characters",
            "Consider using grapheme cluster libraries for text manipulation",
        ],
        "permission_prompts": [
            "Review permission caching logic and expiration",
            "Add debug logging for permission decisions",
            "Test permission persistence across session restarts",
        ],
        "hooks_system": [
            "Test hooks on Windows (PowerShell and CMD)",
            "Verify hook environment variables are set correctly",
            "Add hook execution error reporting",
        ],
        "mcp_issues": [
            "Add connection retry logic with exponential backoff",
            "Improve MCP server startup detection",
            "Add diagnostic logging for MCP protocol exchanges",
        ],
        "windows_platform": [
            "Replace Unix-specific shell commands with cross-platform alternatives",
            "Normalize file paths using platform-appropriate separators",
            "Test on Windows with both PowerShell and CMD",
        ],
        "panics": [
            "Add panic handlers with stack traces",
            "Review unsafe operations in affected code paths",
            "Add bounds checking for array/string operations",
        ],
        "crashes": [
            "Add crash reporting with stack traces",
            "Wrap critical code paths in try-catch with logging",
            "Set up automated crash dump collection",
        ],
        "hangs": [
            "Add timeouts to all blocking operations",
            "Implement deadlock detection logging",
            "Review synchronization primitives for potential deadlocks",
        ],
        "configuration": [
            "Add config file validation on startup",
            "Improve error messages for config parsing failures",
            "Document all configuration options",
        ],
        "statusline": [
            "Review statusline update logic for race conditions",
            "Add unit tests for statusline formatting",
            "Test with various terminal sizes and types",
        ],
        "terminal_rendering": [
            "Test rendering with various terminal emulators",
            "Review ANSI escape sequence handling",
            "Add fallback rendering for unsupported terminals",
        ],
        "tool_behavior": [
            "Review tool documentation for accuracy",
            "Add integration tests for tool edge cases",
            "Improve error messages when tools fail",
        ],
    }

    for phrase in top_phrases:
        if phrase in phrase_actions:
            actions.extend(phrase_actions[phrase][:2])

    if not actions:
        actions = [
            "Investigate common patterns across reported issues",
            "Add targeted logging to identify root cause",
            "Create reproduction steps from issue reports",
        ]

    return actions[:3]


def generate_recommendations(clusters: List[Dict], trends: Dict) -> List[Dict]:
    """Generate actionable recommendations for top pain clusters."""
    recommendations = []

    # Sort clusters by severity
    sorted_clusters = sorted(clusters, key=lambda c: c.get("severity", {}).get("total", 0), reverse=True)

    # Get trending up cluster names
    trending_up_names = {t["name"] for t in trends.get("trending_up", [])}
    new_this_week_names = {t["name"] for t in trends.get("new_this_week", [])}

    for cluster in sorted_clusters[:5]:
        velocity = cluster.get("velocity", {})
        score = cluster.get("severity", {}).get("total", 0)

        is_trending_up = cluster["name"] in trending_up_names
        is_new = cluster["name"] in new_this_week_names

        if is_trending_up:
            trend_indicator = "📈 Accelerating"
        elif is_new:
            trend_indicator = "🆕 New this week"
        elif velocity.get("weekly_trend") == "decelerating":
            trend_indicator = "📉 Improving"
        else:
            trend_indicator = "➡️ Stable"

        recommendation = {
            "cluster_name": cluster["name"],
            "priority": generate_priority(score, velocity),
            "severity_score": score,
            "issue_count": len(cluster["issues"]),
            "root_cause": cluster["root_cause"],
            "team": cluster["team"],
            "trending": trend_indicator,
            "velocity": velocity,
            "sample_issues": [
                {"title": i["title"], "url": i["html_url"], "comments": i.get("comments", 0)}
                for i in cluster["issues"][:3]
            ],
            "action_items": generate_action_items(cluster),
        }
        recommendations.append(recommendation)

    return recommendations[:3]


def generate_report(clusters: List[Dict], trends: Dict, recommendations: List[Dict],
                    total_issues: int, now: datetime) -> str:
    """Generate the final markdown report."""

    sorted_clusters = sorted(clusters, key=lambda c: c.get("severity", {}).get("total", 0), reverse=True)

    # Calculate summary stats
    critical_clusters = [c for c in clusters if c.get("severity", {}).get("total", 0) >= 50]
    trending_up_count = len(trends.get("trending_up", [])) + len(trends.get("new_this_week", []))
    trending_down_count = len(trends.get("trending_down", []))

    report = []
    report.append("# Claude Code Pain Point Analysis Report")
    report.append(f"\n*Generated: {now.strftime('%Y-%m-%d %H:%M UTC')}*")
    report.append(f"\n*Analysis Period: Last {DAYS_TO_FETCH} days | {total_issues} issues analyzed*")

    # Executive Summary
    report.append("\n## Executive Summary")

    if sorted_clusters:
        top_issue = sorted_clusters[0]["name"]
        top_velocity = sorted_clusters[0].get("velocity", {})
        summary = f"Analyzed {total_issues} issues across {len(clusters)} distinct problem clusters. "

        if critical_clusters:
            summary += f"**{len(critical_clusters)} cluster(s)** require priority attention. "

        summary += f"Top pain point: **{top_issue}** "

        if top_velocity.get("weekly_trend") == "accelerating":
            summary += "(and accelerating). "
        else:
            summary += f"({len(sorted_clusters[0]['issues'])} issues). "

        if trending_up_count > trending_down_count:
            summary += f"Overall trend: **{trending_up_count} problem areas worsening**."
        elif trending_down_count > trending_up_count:
            summary += f"Overall trend: **{trending_down_count} problem areas improving**."
        else:
            summary += "Overall trend: **stable**."
    else:
        summary = f"Analyzed {total_issues} issues. No significant patterns detected."

    report.append(summary)

    # Velocity Summary
    report.append("\n### Pain Velocity Overview")
    report.append("\n| Cluster | Issues | Daily Rate | Trend | Recent vs Prior Week |")
    report.append("|---------|--------|------------|-------|---------------------|")
    for cluster in sorted_clusters[:8]:
        v = cluster.get("velocity", {})
        trend_emoji = {"accelerating": "🔺", "decelerating": "🔻", "stable": "➡️"}.get(v.get("weekly_trend", "stable"), "➡️")
        report.append(f"| {cluster['name'][:30]} | {len(cluster['issues'])} | {v.get('daily_rate', 0)}/day | {trend_emoji} | {v.get('recent_week', 0)} vs {v.get('prior_week', 0)} |")

    # Top Pain Clusters
    report.append("\n## Top Pain Clusters")
    report.append("\n*Ranked by severity score (max 155)*\n")

    for i, cluster in enumerate(sorted_clusters[:10], 1):
        severity = cluster.get("severity", {})
        velocity = cluster.get("velocity", {})
        score = severity.get("total", 0)
        breakdown = severity.get("breakdown", {})

        if score >= 50:
            severity_emoji = "🔴"
        elif score >= 30:
            severity_emoji = "🟡"
        else:
            severity_emoji = "🟢"

        trend_emoji = {"accelerating": "📈", "decelerating": "📉", "stable": ""}.get(velocity.get("weekly_trend", "stable"), "")

        report.append(f"### {i}. {severity_emoji} {cluster['name']} {trend_emoji}")
        report.append(f"\n**Severity:** {score}/155 | **Issues:** {len(cluster['issues'])} | **Velocity:** {velocity.get('daily_rate', 0)}/day")
        report.append(f"\n**Team:** {cluster['team']}")
        report.append(f"\n**Root Cause:** {cluster['root_cause']}")

        if breakdown:
            report.append("\n<details><summary>Score Breakdown</summary>\n")
            for factor, points in breakdown.items():
                if points > 0:
                    report.append(f"- {factor.replace('_', ' ').title()}: +{points}")
            report.append("\n</details>")

        # Sample issues - show most commented first
        sample_issues = sorted(cluster["issues"], key=lambda x: x.get("comments", 0), reverse=True)[:3]
        report.append("\n**Representative Issues:**")
        for issue in sample_issues:
            comments = issue.get("comments", 0)
            state = "✅" if issue.get("state") == "closed" else "⬚"
            title = issue['title'][:55] + "..." if len(issue['title']) > 55 else issue['title']
            report.append(f"- {state} [{title}]({issue['html_url']}) ({comments} comments)")

        report.append("")

    # Trending Section
    report.append("\n## 📈 Trending Up (Getting Worse)")
    trending_up = trends.get("trending_up", []) + trends.get("new_this_week", [])
    if trending_up:
        report.append("\n| Problem Area | Recent Week | Prior Week | Change | Severity |")
        report.append("|--------------|-------------|------------|--------|----------|")
        for t in trending_up[:5]:
            change = t.get("change_pct", "new")
            change_str = f"+{change}%" if isinstance(change, int) else "🆕 new"
            report.append(f"| {t['name']} | {t['recent_week']} | {t['prior_week']} | {change_str} | {t['severity']} |")
    else:
        report.append("\n*No problem areas are trending worse.*")

    report.append("\n## 📉 Trending Down (Improving)")
    if trends.get("trending_down"):
        report.append("\n| Problem Area | Recent Week | Prior Week | Improvement | Severity |")
        report.append("|--------------|-------------|------------|-------------|----------|")
        for t in trends["trending_down"][:5]:
            report.append(f"| {t['name']} | {t['recent_week']} | {t['prior_week']} | -{t['change_pct']}% | {t['severity']} |")
    else:
        report.append("\n*No significant improvements detected.*")

    # Recommended Actions
    report.append("\n## Recommended Actions")

    for i, rec in enumerate(recommendations, 1):
        velocity = rec.get("velocity", {})
        report.append(f"\n### Action {i}: {rec['cluster_name']}")
        report.append(f"\n**{rec['priority']}** | Score: {rec['severity_score']} | {rec['trending']} | {velocity.get('daily_rate', 0)} issues/day")
        report.append(f"\n**Owner:** {rec['team']}")
        report.append(f"\n**Root Cause:** {rec['root_cause']}")

        report.append("\n**Recommended Steps:**")
        for j, action in enumerate(rec["action_items"], 1):
            report.append(f"{j}. {action}")

        report.append("\n**Key Issues:**")
        for issue in rec["sample_issues"]:
            title = issue['title'][:45] + "..." if len(issue['title']) > 45 else issue['title']
            report.append(f"- [{title}]({issue['url']}) ({issue['comments']} comments)")

    # Footer
    report.append("\n---")
    report.append(f"\n*Auto-generated by Claude Code Pain Point Analyzer v2*")

    return "\n".join(report)


def main():
    """Main entry point."""
    print("=" * 60)
    print("Claude Code Pain Point Analyzer v2")
    print("=" * 60)

    now = datetime.utcnow()

    # Step 1: Fetch issues
    print("\n[1/6] Fetching issues...")
    try:
        issues = fetch_issues(DAYS_TO_FETCH)
    except Exception as e:
        print(f"Error fetching issues: {e}")
        print("\nTip: Set GITHUB_TOKEN environment variable to avoid rate limits.")
        return

    if not issues:
        print("No issues found in the specified time period.")
        return

    # Step 2: Cluster issues
    print("\n[2/6] Clustering issues by content similarity...")
    clusters = cluster_issues(issues)

    # Step 3: Score severity
    print("\n[3/6] Calculating severity scores...")
    for cluster in clusters:
        cluster["severity"] = calculate_severity_score(cluster, now)

    # Step 4: Calculate velocity
    print("\n[4/6] Calculating pain velocity...")
    for cluster in clusters:
        cluster["velocity"] = calculate_velocity(cluster, now)

    # Step 5: Detect trends
    print("\n[5/6] Detecting trends (this week vs last week)...")
    trends = detect_trends(clusters, now)
    print(f"  Accelerating: {len(trends.get('trending_up', []))} clusters")
    print(f"  New this week: {len(trends.get('new_this_week', []))} clusters")
    print(f"  Improving: {len(trends.get('trending_down', []))} clusters")

    # Step 6: Generate recommendations
    print("\n[6/6] Generating recommendations...")
    recommendations = generate_recommendations(clusters, trends)

    # Generate report
    print("\n" + "=" * 60)
    print("REPORT")
    print("=" * 60)

    report = generate_report(clusters, trends, recommendations, len(issues), now)

    print("\n")
    print(report)

    # Save report
    report_filename = f"pain_report_{now.strftime('%Y%m%d_%H%M')}.md"
    with open(report_filename, "w") as f:
        f.write(report)
    print(f"\n\n✅ Report saved to: {report_filename}")


if __name__ == "__main__":
    main()
