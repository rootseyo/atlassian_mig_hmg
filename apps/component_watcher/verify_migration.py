"""Jira DC vs Jira Cloud Component Watcher 마이그레이션 검증 CLI 진입점."""

import argparse
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cw_core.compat import ensure_windows_pwd_compat

ensure_windows_pwd_compat()

from cw_core.config import find_default_projects_file, load_config, load_projects
from cw_core.logging_utils import setup_logging
from cw_core.reporting import print_verification_summary, write_verification_csv
from cw_core.service import ComponentWatcherService


def parse_args(default_projects_file: Path) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Jira Component Watcher Migration Verifier"
    )
    parser.add_argument(
        "--env", choices=["stg", "ops"], help="Source (Jira DC) environment"
    )
    parser.add_argument(
        "--source-env", choices=["stg", "ops"], help="Source (Jira DC) environment"
    )
    parser.add_argument(
        "--target-env",
        choices=["sandbox", "stg", "ops"],
        help="Target (Jira Cloud) environment",
    )
    parser.add_argument(
        "--target",
        choices=["sandbox", "stg", "ops"],
        help="Target (Jira Cloud) environment",
    )
    parser.add_argument(
        "--file",
        default=str(default_projects_file),
        help="Path to projects file (default: data/projects.txt)",
    )
    parser.add_argument(
        "--output",
        default=str(SCRIPT_DIR / "report.csv"),
        help="Path to output CSV report (default: ./report.csv)",
    )
    return parser.parse_args()


def main() -> int:
    default_projects_file = find_default_projects_file(SCRIPT_DIR)
    args = parse_args(default_projects_file)

    try:
        config = load_config(
            script_dir=SCRIPT_DIR,
            source_env=args.source_env or args.env,
            target_env=args.target_env or args.target,
            need_target=True,
            require_env_file=False,
        )
    except FileNotFoundError as e:
        print(f"Error: {e}")
        return 1

    missing_vars = config.validate(require_dc=True, require_cloud=False)
    if missing_vars:
        print(f"Error: Missing required DC environment variables: {', '.join(missing_vars)}")
        return 1

    try:
        projects, resolved_projects_path = load_projects(
            args.file, script_dir=SCRIPT_DIR
        )
    except FileNotFoundError as e:
        print(f"Error: {e}")
        return 1

    if not projects:
        print("No projects to process.")
        return 0

    output_path = Path(args.output).expanduser().resolve()
    config.print_target_domain_info("마이그레이션 검증 (DC vs Cloud)")

    logger = setup_logging(config.log_file, header="Verification Log Started")
    service = ComponentWatcherService(config, logger)

    print(
        f"\nStarting verification for {len(projects)} projects "
        f"(from '{resolved_projects_path}')..."
    )
    print(f"Saving comparison results to {output_path}")

    csv_rows, summary_stats = service.run_verification(projects)
    write_verification_csv(csv_rows, output_path)
    print_verification_summary(summary_stats, output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
