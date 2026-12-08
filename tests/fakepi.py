"""A stand-in for the pi process: it plays scripted turns and reaches Attest's tools over
the bridge exactly as pi/extension.ts does, so the bridge and the pacing are exercised."""

import json
import threading
import urllib.request


class FakePi:
    def __init__(self, turns):
        self.turns = list(turns)  # each turn is a list of (tool, args) calls, or a string the model says
        self.sent, self.ledgers, self.results = [], [], []
        self.specs = None
        self.aborted = False

    def start(self, url, token, emit):
        self.url, self.token, self.emit = url, token, emit
        return self

    def _bridge(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.url + path, data=data, headers={"X-Attest-Token": self.token})
        with urllib.request.urlopen(request) as response:
            return json.loads(response.read())

    def send(self, **command):
        self.sent.append(command)
        if command["type"] == "prompt":
            threading.Thread(target=self._run, daemon=True).start()
        elif command["type"] == "abort":
            self.aborted = True

    def _run(self):
        self.specs = self.specs or self._bridge("/tools")
        while self.turns:
            ledger = self._bridge("/ledger")["text"]  # also waits until the last turn_end was handled
            if self.aborted:
                break
            self.ledgers.append(ledger)
            turn = self.turns.pop(0)
            calls = [] if isinstance(turn, str) else turn
            ended = False
            for name, args in calls:
                result = self._bridge("/call", {"name": name, "args": args})
                self.results.append(result["text"])
                ended = ended or result["terminate"]
            content = [{"type": "toolCall", "name": name} for name, _ in calls] or [{"type": "text", "text": turn}]
            self.emit({"type": "turn_end", "message": {"role": "assistant", "content": content}})
            if ended or not calls:
                break
        self.emit({"type": "agent_settled", "aborted": self.aborted})

    def steers(self):
        return [c["message"] for c in self.sent if c["type"] == "steer"]

    def prompts(self):
        return [c["message"] for c in self.sent if c["type"] == "prompt"]

    def diagnostics(self):
        return ""

    def close(self):
        pass


def areas(*exercises):
    """A change-area answer as the model gives it: what to exercise and what must hold there."""
    return json.dumps([{"exercise": text, "expect": "As before the change"} for text in exercises])
