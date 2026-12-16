import unittest
from unittest.mock import Mock, patch

import convert_adf
from convert_adf import CloudClient, RATE_LIMITS


def response(status, headers=None):
    r = Mock(status_code=status, headers=headers or {})
    r.json.return_value = {}
    return r


class RateLimitLogTests(unittest.TestCase):
    def setUp(self):
        RATE_LIMITS.reset()
        self.addCleanup(RATE_LIMITS.reset)

    def client(self, *responses):
        session = Mock()
        session.request.side_effect = list(responses)
        return CloudClient('https://cloud.example', ('a', 'b'), session=session)

    def test_429_headers_are_recorded_and_request_retried(self):
        limited = response(429, {'RateLimit-Reason': 'jira-burst-based', 'Retry-After': '3',
                                 'X-RateLimit-Limit': '100', 'ATL-TraceId': 'trace-1', 'Authorization': 'secret'})
        client = self.client(limited, response(200, {'X-RateLimit-NearLimit': 'true'}))
        with patch('convert_adf.time.sleep') as sleep:
            self.assertEqual(client.request('GET', '/rest/api/3/issue/AA-1?fields=x').status_code, 200)
        sleep.assert_called_once_with(3.0)
        snap = RATE_LIMITS.snapshot()
        self.assertEqual((snap['total_429'], snap['by_reason'], snap['near_limit_responses']),
                         (1, {'jira-burst-based': 1}, 1))
        event = snap['events'][0]
        self.assertEqual((event['path'], event['attempt'], event['waited_seconds']), ('/rest/api/3/issue/AA-1', 1, 3.0))
        self.assertEqual(event['headers'], {'RateLimit-Reason': 'jira-burst-based', 'Retry-After': '3',
                                            'X-RateLimit-Limit': '100', 'ATL-TraceId': 'trace-1'})
        self.assertIn('jira-burst-based 1회', RATE_LIMITS.summary_line())

    def test_final_429_is_recorded_without_wait_and_missing_reason_is_labelled(self):
        client = self.client(*[response(429) for _ in range(4)])
        with patch('convert_adf.time.sleep'), self.assertRaises(RuntimeError):
            client.request('GET', '/rest/api/3/myself')
        snap = RATE_LIMITS.snapshot()
        self.assertEqual(snap['by_reason'], {'(헤더 없음)': 4})
        self.assertEqual(snap['events'][-1]['waited_seconds'], 0)

    def test_no_429_no_summary(self):
        self.client(response(200)).request('GET', '/rest/api/3/myself')
        self.assertIsNone(RATE_LIMITS.summary_line())


if __name__ == '__main__':
    unittest.main()
