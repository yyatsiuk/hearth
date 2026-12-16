"""Counterexamples for the daemon logging AST check."""

import textwrap
from pathlib import Path

import pytest

from tests.unit import test_logging_arguments as guard


def problems(tmp_path: Path, source: str) -> list[str]:
    path = tmp_path / "example.py"
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return guard.inspect_file(path)[1]


@pytest.mark.parametrize(
    "message", ["template", '"x" + suffix', '"x%s" % value', '"{}".format(value)']
)
def test_message_must_be_literal(tmp_path: Path, message: str) -> None:
    assert problems(tmp_path, f"logger.info({message})")


@pytest.mark.parametrize(
    "argument", ["err.args", "err.args[0]", "err.__cause__", "err.__context__"]
)
def test_exception_detail(tmp_path: Path, argument: str) -> None:
    assert problems(tmp_path, f"try: read()\nexcept Exception as err: log.info('x %s', {argument})")


@pytest.mark.parametrize("source", ["str(err)", "repr(err)", 'f"detail {err}"'])
def test_local_exception_alias(tmp_path: Path, source: str) -> None:
    assert problems(
        tmp_path,
        "def read():\n try: fetch()\n except Exception as err:\n"
        f"  reason = {source}\n  log.info('x %s', reason)",
    )


@pytest.mark.parametrize(
    "statement",
    ["log.info('x %s', task.exception())", "reason = future.exception()\nlog.info('x %s', reason)"],
)
def test_future_exception(tmp_path: Path, statement: str) -> None:
    assert problems(tmp_path, statement)


@pytest.mark.parametrize("alias", ["audit_log", "diag"])
def test_named_module_logger(tmp_path: Path, alias: str) -> None:
    assert problems(
        tmp_path,
        f"import logging\n{alias} = logging.getLogger(__name__)\n{alias}.log(20, f'x {{value}}')",
    )


def test_locals_in_different_functions_are_independent(tmp_path: Path) -> None:
    assert not problems(
        tmp_path,
        """
        def first():
            try: fetch()
            except Exception as error:
                cause = str(error)
                log.info("failed (%s)", type(error).__name__, exc_info=error)
        def second(cause):
            log.info({"operation": "diagnostic", "kind": cause})
    """,
    )


def test_closure_keeps_its_exception_binding(tmp_path: Path) -> None:
    assert problems(
        tmp_path,
        """
        def read():
            try: fetch()
            except Exception as err:
                def report():
                    log.info("failed %s", err)
                report()
    """,
    )


def test_narrowed_exception_and_fstring_argument(tmp_path: Path) -> None:
    assert (
        len(
            problems(
                tmp_path,
                """
        if isinstance(result, TimeoutError):
            logger.warning("x %s", result)
        logger.info("x %s", f"page {value}")
    """,
            )
        )
        == 2
    )


@pytest.mark.parametrize("expr", ["str(err)", "repr(err)", "f'{err}'", "err.args", "err.args[0]"])
@pytest.mark.parametrize("alias", [False, True])
def test_structured_exception_values(tmp_path: Path, expr: str, alias: bool) -> None:
    assert problems(
        tmp_path,
        f"""
        def read():
            try: fetch()
            except Exception as err:
                detail = {expr}
                log.warning({{"reason": {"detail" if alias else expr}}})
    """,
    )
