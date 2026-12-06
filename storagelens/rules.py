"""Cleanup rules: which folders are regenerable, and how safe they are to remove.

Each rule says WHAT a folder is, WHY it is (or is not) safe to remove, and HOW
to remove it. Where the owning tool has its own clean command, that command is
preferred over deleting files by hand, because the tool knows its own layout.

safety:
  "safe"   - a cache or build output that the owning tool rebuilds on demand.
             Removing it costs only time or bandwidth.
  "review" - removable, but you may lose something you care about (a
             downloaded model, an emulator image, a project's dependencies).

The commands below are suggestions for the person to review; StorageLens
never runs them.
"""

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

# Categories drive colours in the UI and grouping in the JSON report.
CATEGORIES = {
    "package_cache": "Package caches",
    "build_output": "Build outputs",
    "ai_model": "AI models",
    "emulator": "Emulators & simulators",
    "app_cache": "App caches",
    "trash": "Trash",
    "other": "Other",
}


@dataclass
class Rule:
    id: str
    title: str
    category: str
    safety: str  # "safe" | "review"
    rationale: str
    # Fixed locations, relative to the scanned root (normally $HOME).
    paths: List[str] = field(default_factory=list)
    # Or: a directory basename to match anywhere under the root.
    dirname: Optional[str] = None
    # For dirname rules: a sibling file that must exist next to the match,
    # so that e.g. "target" only counts when Cargo.toml is beside it.
    sibling_marker: Optional[Tuple[str, ...]] = None
    # For dirname rules: only count the match when its project looks idle
    # (newest entry directly in the project folder older than this many days).
    idle_days: Optional[int] = None
    # A tool command that cleans this up properly, if one exists.
    tool_command: Optional[str] = None


RULES: List[Rule] = [
    # ---- Package caches (safe) -------------------------------------------
    Rule("npm-cache", "npm cache", "package_cache", "safe",
         "npm re-downloads packages into this cache on demand.",
         paths=[".npm/_cacache"], tool_command="npm cache clean --force"),
    Rule("yarn-cache", "Yarn cache", "package_cache", "safe",
         "Yarn re-downloads packages on demand.",
         paths=["Library/Caches/Yarn"], tool_command="yarn cache clean"),
    Rule("pnpm-store", "pnpm store", "package_cache", "safe",
         "pnpm prune removes packages no project references.",
         paths=["Library/pnpm/store"], tool_command="pnpm store prune"),
    Rule("pip-cache", "pip cache", "package_cache", "safe",
         "pip re-downloads wheels on demand.",
         paths=["Library/Caches/pip", ".cache/pip"], tool_command="pip3 cache purge"),
    Rule("uv-cache", "uv cache", "package_cache", "safe",
         "uv re-downloads packages on demand.",
         paths=[".cache/uv"], tool_command="uv cache clean"),
    Rule("puppeteer-cache", "Puppeteer browsers", "package_cache", "safe",
         "Puppeteer downloads its browser again on next install.",
         paths=[".cache/puppeteer"]),
    Rule("playwright-cache", "Playwright browsers", "package_cache", "safe",
         "Playwright downloads browsers again with 'npx playwright install'.",
         paths=["Library/Caches/ms-playwright"]),
    Rule("homebrew-cache", "Homebrew downloads", "package_cache", "safe",
         "Old bottles and downloads; brew cleanup removes them.",
         paths=["Library/Caches/Homebrew"], tool_command="brew cleanup --prune=all"),
    Rule("gradle-cache", "Gradle caches", "package_cache", "safe",
         "Gradle rebuilds its dependency and build caches on demand.",
         paths=[".gradle/caches", ".gradle/wrapper/dists"]),
    Rule("go-modcache", "Go module cache", "package_cache", "safe",
         "Go re-downloads modules on demand.",
         paths=["go/pkg/mod"], tool_command="go clean -modcache"),
    Rule("cargo-registry", "Cargo registry cache", "package_cache", "safe",
         "Cargo re-downloads crates on demand.",
         paths=[".cargo/registry/cache", ".cargo/registry/src"]),
    Rule("conda-pkgs", "Conda package cache", "package_cache", "safe",
         "conda clean removes unused tarballs and packages.",
         paths=["anaconda3/pkgs", "miniconda3/pkgs", ".conda/pkgs", "opt/anaconda3/pkgs"],
         tool_command="conda clean --all --yes"),
    Rule("nuget-cache", "NuGet packages", "package_cache", "safe",
         "NuGet restores packages on demand.",
         paths=[".nuget/packages"], tool_command="dotnet nuget locals all --clear"),
    Rule("maven-repo", "Maven local repository", "package_cache", "review",
         "Re-downloaded on demand, but may hold locally installed artifacts.",
         paths=[".m2/repository"]),
    Rule("cabal-stack", "Haskell (cabal/stack) store", "package_cache", "review",
         "Rebuildable, but rebuilding GHC toolchains is slow.",
         paths=[".cabal/packages", ".stack/pantry", ".stack/programs"]),

    # ---- Build outputs ---------------------------------------------------
    Rule("xcode-deriveddata", "Xcode DerivedData", "build_output", "safe",
         "Xcode rebuilds intermediate products and indexes on the next build.",
         paths=["Library/Developer/Xcode/DerivedData"]),
    Rule("next-build", "Next.js build output (.next)", "build_output", "safe",
         "Regenerated by 'next build' / 'next dev'.",
         dirname=".next", sibling_marker=("package.json",)),
    Rule("turbo-cache", "Turborepo cache (.turbo)", "build_output", "safe",
         "Regenerated by turbo.", dirname=".turbo"),
    Rule("rust-target", "Rust build output (target)", "build_output", "safe",
         "Regenerated by cargo build.",
         dirname="target", sibling_marker=("Cargo.toml",), tool_command="cargo clean"),
    Rule("gradle-build", "Gradle project build output", "build_output", "safe",
         "Regenerated by gradle build.",
         dirname="build", sibling_marker=("build.gradle", "build.gradle.kts")),
    Rule("idle-node-modules", "node_modules in idle projects", "build_output", "review",
         "npm/pnpm/yarn install restores these, but check the project is really idle.",
         dirname="node_modules", sibling_marker=("package.json",), idle_days=90),
    Rule("idle-venv", "Python virtualenvs in idle projects", "build_output", "review",
         "Recreatable from requirements, if the project pins them.",
         dirname=".venv", idle_days=90),

    # ---- AI models (review) ---------------------------------------------
    Rule("ollama-models", "Ollama models", "ai_model", "review",
         "Re-download with 'ollama pull'; remove one model with 'ollama rm <name>'.",
         paths=[".ollama/models"], tool_command="ollama list   # then: ollama rm <model>"),
    Rule("lmstudio-models", "LM Studio models", "ai_model", "review",
         "Large downloaded weights; delete unused models from LM Studio.",
         paths=[".lmstudio/models", ".cache/lm-studio/models"]),
    Rule("huggingface-cache", "Hugging Face cache", "ai_model", "review",
         "Models and datasets re-download on demand; 'hf cache' can prune.",
         paths=[".cache/huggingface"]),
    Rule("torch-cache", "PyTorch hub cache", "ai_model", "review",
         "Pretrained weights re-download on demand.", paths=[".cache/torch"]),
    Rule("nlp-data", "NLP corpora (gensim/nltk)", "ai_model", "review",
         "Re-downloadable corpora and embeddings.", paths=["gensim-data", "nltk_data"]),

    # ---- Emulators & simulators (review) --------------------------------
    Rule("android-sdk", "Android SDK & emulators", "emulator", "review",
         "Emulator images and SDK packages; remove unused ones in Android Studio's SDK Manager.",
         paths=["Library/Android/sdk", ".android/avd"]),
    Rule("ios-simulators", "iOS simulator devices", "emulator", "review",
         "'xcrun simctl delete unavailable' removes devices for runtimes you no longer have.",
         paths=["Library/Developer/CoreSimulator/Devices"],
         tool_command="xcrun simctl delete unavailable"),
    Rule("ios-devicesupport", "iOS DeviceSupport symbols", "emulator", "review",
         "Debug symbols per iOS version; Xcode re-copies them when a device connects.",
         paths=["Library/Developer/Xcode/iOS DeviceSupport"]),
    Rule("xcode-archives", "Xcode Archives", "emulator", "review",
         "App archives; keep the ones you may need to re-submit or symbolicate.",
         paths=["Library/Developer/Xcode/Archives"]),
    Rule("docker-data", "Docker Desktop disk image", "emulator", "review",
         "Images, containers and volumes; prune from Docker ('docker system prune').",
         paths=["Library/Containers/com.docker.docker/Data"],
         tool_command="docker system df   # then: docker system prune"),

    # ---- Misc ---------------------------------------------------------------
    Rule("trash", "Trash", "trash", "review",
         "Files you already deleted; emptying Trash frees the space.", paths=[".Trash"]),
    Rule("user-caches", "Other app caches (~/Library/Caches)", "app_cache", "review",
         "Apps usually rebuild caches, but quit them first.", paths=["Library/Caches"]),
]

RULES_BY_ID = {r.id: r for r in RULES}
DIRNAME_RULES = {}
for _r in RULES:
    if _r.dirname:
        DIRNAME_RULES.setdefault(_r.dirname, []).append(_r)
