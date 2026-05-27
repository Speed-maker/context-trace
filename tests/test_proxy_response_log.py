import json
import unittest

from proxy import (
    aggregate_chat_completion_chunks,
    format_response_log,
    parse_sse_events,
    should_persist_capture,
)


class ProxyResponseLogTests(unittest.TestCase):
    def test_sse_chunks_are_aggregated_into_chat_completion(self):
        sse = "\n\n".join(
            [
                'data: {"id":"chat-1","object":"chat.completion.chunk","created":1,"model":"deepseek-chat","choices":[{"index":0,"delta":{"role":"assistant","content":""},"finish_reason":null}]}',
                'data: {"id":"chat-1","object":"chat.completion.chunk","created":1,"model":"deepseek-chat","choices":[{"index":0,"delta":{"content":"hello"},"finish_reason":null}]}',
                'data: {"id":"chat-1","object":"chat.completion.chunk","created":1,"model":"deepseek-chat","choices":[{"index":0,"delta":{"content":" world"},"finish_reason":"stop"}],"usage":{"prompt_tokens":3,"completion_tokens":2,"total_tokens":5}}',
                "data: [DONE]",
            ]
        )

        payload = json.loads(format_response_log(sse.encode(), "text/event-stream"))

        self.assertEqual(payload["id"], "chat-1")
        self.assertEqual(payload["object"], "chat.completion")
        self.assertEqual(payload["created"], 1)
        self.assertEqual(payload["model"], "deepseek-chat")
        self.assertEqual(payload["choices"][0]["message"]["role"], "assistant")
        self.assertEqual(payload["choices"][0]["message"]["content"], "hello world")
        self.assertEqual(payload["choices"][0]["finish_reason"], "stop")
        self.assertEqual(payload["usage"]["total_tokens"], 5)

    def test_parse_sse_events_ignores_done(self):
        events = parse_sse_events('data: {"ok": true}\n\ndata: [DONE]\n\n')

        self.assertEqual(events, [{"ok": True}])

    def test_non_stream_json_is_pretty_printed(self):
        payload = json.loads(format_response_log(b'{"answer":"pong"}', "application/json"))

        self.assertEqual(payload, {"answer": "pong"})

    def test_non_json_text_is_written_as_text(self):
        self.assertEqual(format_response_log(b"plain response", "text/plain"), "plain response")

    def test_tool_call_arguments_are_joined_by_index(self):
        events = [
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call-1",
                                    "type": "function",
                                    "function": {"name": "lookup", "arguments": '{"q"'},
                                }
                            ],
                        },
                    }
                ]
            },
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {"index": 0, "function": {"arguments": ':"weather"}'}}
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        ]

        payload = aggregate_chat_completion_chunks(events)
        tool_call = payload["choices"][0]["message"]["tool_calls"][0]

        self.assertEqual(tool_call["id"], "call-1")
        self.assertEqual(tool_call["type"], "function")
        self.assertEqual(tool_call["function"]["name"], "lookup")
        self.assertEqual(tool_call["function"]["arguments"], '{"q":"weather"}')
        self.assertEqual(payload["choices"][0]["finish_reason"], "tool_calls")

    def test_tool_call_response_is_not_persisted_as_formal_capture(self):
        payload = {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "checking",
                        "tool_calls": [{"id": "call-1"}],
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        }

        self.assertFalse(should_persist_capture(payload))

    def test_final_response_is_persisted_as_formal_capture(self):
        payload = {
            "choices": [
                {
                    "message": {"role": "assistant", "content": "final answer"},
                    "finish_reason": "stop",
                }
            ]
        }

        self.assertTrue(should_persist_capture(payload))


if __name__ == "__main__":
    unittest.main()
