"""One public-page read per benchmark 3 arm. The pilot runs this module; tests do not."""

import argparse
import subprocess

from evals.capability.b3_rivals import PAGESIFT_TAG
from evals.capability.containers import PROXY
from evals.capability.crawl4ai import IMAGE as CRAWL_IMAGE

PAGE = "https://example.com/"
_PROXY = (
    f"--env=HTTP_PROXY={PROXY}",
    f"--env=HTTPS_PROXY={PROXY}",
    f"--env=http_proxy={PROXY}",
    f"--env=https_proxy={PROXY}",
)
_PLAYWRIGHT = (
    "const {chromium}=require('playwright');"
    "(async()=>{const browser=await chromium.launch({headless:true,"
    "proxy:{server:process.env.HTTPS_PROXY}});const page=await browser.newPage();"
    "const response=await page.goto(process.argv[1]);"
    "if(!response||response.status()>=400) process.exit(1);await browser.close();})()"
)


def _curl(image: str, network: str) -> tuple[str, ...]:
    return (
        "docker",
        "run",
        "--rm",
        "--network",
        network,
        *_PROXY,
        "--entrypoint",
        "curl",
        image,
        "-fsS",
        "-o",
        "/dev/null",
        "-w",
        "%{http_code}",
        PAGE,
    )


def _browser(image: str, network: str) -> tuple[str, ...]:
    return (
        "docker",
        "run",
        "--rm",
        "--network",
        network,
        *_PROXY,
        "--entrypoint",
        "node",
        image,
        "-e",
        _PLAYWRIGHT,
        PAGE,
    )


def _crawl(network: str, env_file: str) -> tuple[str, ...]:
    script = (
        "import json,os,urllib.request; "
        f"body=json.dumps({{'url':{PAGE!r}}}).encode(); "
        "req=urllib.request.Request('http://capbench-crawl4ai:11235/md',data=body,"
        "headers={'Authorization':'Bearer '+os.environ['CRAWL4AI_API_TOKEN'],"
        "'Content-Type':'application/json'}); "
        "print(urllib.request.urlopen(req,timeout=60).status)"
    )
    return (
        "docker",
        "run",
        "--rm",
        "--network",
        network,
        "--env-file",
        env_file,
        "--entrypoint",
        "python3",
        CRAWL_IMAGE,
        "-c",
        script,
    )


def _pagesift(network: str) -> tuple[str, ...]:
    return (
        "docker",
        "run",
        "--rm",
        "--network",
        network,
        *_PROXY,
        "--entrypoint",
        "pagesift",
        PAGESIFT_TAG,
        "scrape",
        PAGE,
    )


def probe_commands(image: str, network: str, env_file: str) -> dict[str, tuple[str, ...]]:
    """Argv for one read of PAGE. Pass or fail is the process exit code."""
    hearth = ("hearth", "scrape", PAGE)
    return {
        "cc_default": _curl(image, network),
        "cc_hearth3": hearth,
        "cc_hearth_added": hearth,
        "cc_hearth_public": hearth,
        "cc_hearth_installed": hearth,
        "cc_wigolo": _browser(image, network),
        "cc_playwright": _browser(image, network),
        "cc_playwright_ext": ("skip", "extension attaches to the capbench profile"),
        "cc_crawl4ai": _crawl(network, env_file),
        "cc_tavily": ("skip", "every Tavily call spends a credit; the gate measures it"),
        "cc_pagesift": _pagesift(network),
        "gk_default": ("skip", "agent arm has no separate browser"),
        "gk_hearth": hearth,
        "cx_default": ("skip", "codex default has no network"),
        "cx_hearth3": hearth,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--network", required=True)
    parser.add_argument("--env-file", required=True)
    args = parser.parse_args()
    failed = 0
    for arm, argv in probe_commands(args.image, args.network, args.env_file).items():
        if argv[0] == "skip":
            print(f"{arm} skip {argv[1]}")
            continue
        result = subprocess.run(argv, check=False)  # noqa: S603 -- probe argv from this module
        status = "pass" if result.returncode == 0 else "fail"
        failed += status == "fail"
        print(f"{arm} {status}")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
