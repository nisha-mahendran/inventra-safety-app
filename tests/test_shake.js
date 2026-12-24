const assert = require("node:assert/strict");
const test = require("node:test");

const { createShakeDetector } = require("../frontend/shake.js");

function motion(x, y = 0, z = 0) {
  return { acceleration: { x, y, z } };
}

test("triggers when movement reaches the configured threshold", () => {
  let currentTime = 0;
  let triggers = 0;
  const detector = createShakeDetector({
    threshold: 12,
    now: () => currentTime,
    onShake: () => {
      triggers += 1;
    },
  });

  assert.equal(detector.sample(motion(0)), false);
  currentTime = 100;
  assert.equal(detector.sample(motion(11)), false);
  currentTime = 200;
  assert.equal(detector.sample(motion(23)), false);
  currentTime = 400;
  assert.equal(detector.sample(motion(11)), true);
  assert.equal(triggers, 1);
});

test("debounces repeated shake patterns", () => {
  let currentTime = 0;
  let triggers = 0;
  const detector = createShakeDetector({
    threshold: 12,
    debounceMs: 2000,
    now: () => currentTime,
    onShake: () => {
      triggers += 1;
    },
  });

  detector.sample(motion(0));
  currentTime = 200;
  assert.equal(detector.sample(motion(12)), false);
  currentTime = 500;
  assert.equal(detector.sample(motion(0)), true);
  currentTime = 700;
  assert.equal(detector.sample(motion(12)), false);
  currentTime = 900;
  assert.equal(detector.sample(motion(0)), false);

  currentTime = 2500;
  assert.equal(detector.sample(motion(12)), false);
  currentTime = 2700;
  assert.equal(detector.sample(motion(0)), true);
  assert.equal(triggers, 2);
});

test("suppresses a second shake while an incident is active", () => {
  let currentTime = 0;
  let incidentActive = false;
  let triggers = 0;
  const detector = createShakeDetector({
    threshold: 12,
    debounceMs: 2000,
    now: () => currentTime,
    canTrigger: () => !incidentActive,
    onShake: () => {
      triggers += 1;
      incidentActive = true;
    },
  });

  detector.sample(motion(0));
  currentTime = 200;
  detector.sample(motion(12));
  currentTime = 400;
  assert.equal(detector.sample(motion(0)), true);

  currentTime = 2500;
  detector.sample(motion(12));
  currentTime = 2700;
  assert.equal(detector.sample(motion(0)), false);
  assert.equal(triggers, 1);
});

test("resets its baseline when sensor readings are unavailable", () => {
  let triggers = 0;
  const detector = createShakeDetector({
    threshold: 10,
    onShake: () => {
      triggers += 1;
    },
  });

  detector.sample(motion(0));
  assert.equal(detector.sample({ acceleration: { x: NaN, y: 0, z: 0 } }), false);
  assert.equal(detector.sample(motion(20)), false);
  assert.equal(triggers, 0);
});
