"""Token counts as agents report them, and totals that do not depend on the order of the jobs."""

import unittest

from astronous.observability.spending import AgentJob, TokenCount, read_tokens, summarize_spending


def job(account: str, fresh: int | None, request: str = "request/a") -> AgentJob:
    count = None if fresh is None else TokenCount(fresh)
    return AgentJob("provider-a", account, "model-a", "builder", request, 1, False, False, count)


class SpendingTest(unittest.TestCase):
    def test_counts_are_read_in_the_forms_agents_report(self) -> None:
        separate = {"input_tokens": 1, "output_tokens": 2, "cache_creation_input_tokens": 4}
        self.assertEqual(read_tokens({**separate, "cache_read_input_tokens": 8}), TokenCount(7, 8))
        inside = {"input_tokens": 10, "cached_input_tokens": 6, "output_tokens": 1}
        self.assertEqual(read_tokens(inside), TokenCount(5, 6))
        prompt = {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}
        self.assertEqual(read_tokens(prompt), TokenCount(7))
        self.assertEqual(read_tokens({"tokens": 7}), TokenCount(7))

    def test_usage_without_a_count_is_no_reading_and_not_zero(self) -> None:
        for usage in (None, {}, "many", {"input_tokens": "7"}, {"input_tokens": -1}, {"tokens": True}):
            self.assertIsNone(read_tokens(usage), usage)
        self.assertIsNone(read_tokens({"output_tokens": float("nan")}))
        summary = summarize_spending([job("account-a", None)], ())
        self.assertIsNone(summary["tokens"])
        self.assertIsNone(summary["without_delivery"]["share"])

    def test_order_of_the_jobs_changes_nothing(self) -> None:
        jobs = [job("account-b", 5), job("account-a", 5, "request/b"), job("account-c", None, "")]
        self.assertEqual(summarize_spending(jobs, ("x", "y")), summarize_spending(jobs[::-1], ("y", "x")))


if __name__ == "__main__":
    unittest.main()
