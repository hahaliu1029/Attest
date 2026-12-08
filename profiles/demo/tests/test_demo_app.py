import json
import re
import unittest
from http import HTTPStatus

from profiles.demo.image.demo_app import response_for


class DemoAppTests(unittest.TestCase):
    def test_api_lists_each_seeded_task_in_priority_order(self):
        status, content_type, body = response_for("/api/tasks")
        tasks = json.loads(body)

        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(content_type, "application/json")
        self.assertCountEqual([task["id"] for task in tasks], ["TASK-101", "TASK-102", "TASK-103", "TASK-104"])
        self.assertEqual([task["priority"] for task in tasks], ["high", "high", "medium", "low"])

    def test_task_page_displays_the_api_order(self):
        status, content_type, body = response_for("/")
        api_tasks = json.loads(response_for("/api/tasks")[2])

        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual(content_type, "text/html; charset=utf-8")
        self.assertEqual(re.findall(rb"<td>(TASK-\d+)</td>", body), [task["id"].encode() for task in api_tasks])

    def test_health_and_unknown_route(self):
        self.assertEqual(response_for("/healthz")[0], HTTPStatus.OK)
        self.assertEqual(response_for("/unknown")[0], HTTPStatus.NOT_FOUND)
