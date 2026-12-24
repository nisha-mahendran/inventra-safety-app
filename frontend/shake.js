(function (root) {
  function createShakeDetector({
    threshold,
    onShake,
    canTrigger = () => true,
    debounceMs = 2000,
    now = () => Date.now(),
  }) {
    if (!Number.isFinite(threshold) || threshold <= 0) {
      throw new RangeError("Shake threshold must be a positive number.");
    }
    if (!Number.isFinite(debounceMs) || debounceMs < 0) {
      throw new RangeError("Shake debounce must be a non-negative number.");
    }
    if (typeof onShake !== "function" || typeof canTrigger !== "function") {
      throw new TypeError("Shake callbacks must be functions.");
    }

    let previousSample;
    let lastTriggerAt = Number.NEGATIVE_INFINITY;
    let firstImpulseAt;
    let lastImpulseAt;
    let impulseCount = 0;

    function sample(event) {
      const acceleration = event?.acceleration;
      const gravityAcceleration = event?.accelerationIncludingGravity;
      const reading = [acceleration, gravityAcceleration].find(
        (candidate) =>
          candidate &&
          Number.isFinite(candidate.x) &&
          Number.isFinite(candidate.y) &&
          Number.isFinite(candidate.z),
      );
      if (!reading) {
        previousSample = undefined;
        impulseCount = 0;
        firstImpulseAt = undefined;
        lastImpulseAt = undefined;
        return false;
      }

      const currentSample = { x: reading.x, y: reading.y, z: reading.z };
      const movement = previousSample
        ? Math.hypot(
            currentSample.x - previousSample.x,
            currentSample.y - previousSample.y,
            currentSample.z - previousSample.z,
          )
        : 0;
      previousSample = currentSample;

      const currentTime = now();
      if (firstImpulseAt !== undefined && currentTime - firstImpulseAt > 1200) {
        impulseCount = 0;
        firstImpulseAt = undefined;
        lastImpulseAt = undefined;
      }
      if (movement >= threshold) {
        if (firstImpulseAt === undefined) {
          firstImpulseAt = currentTime;
          lastImpulseAt = currentTime;
          impulseCount = 1;
        } else if (currentTime - lastImpulseAt >= 120) {
          lastImpulseAt = currentTime;
          impulseCount += 1;
        }
      }
      if (impulseCount < 2) {
        return false;
      }

      impulseCount = 0;
      firstImpulseAt = undefined;
      lastImpulseAt = undefined;
      if (
        currentTime - lastTriggerAt < debounceMs ||
        !canTrigger()
      ) {
        return false;
      }
      lastTriggerAt = currentTime;
      onShake();
      return true;
    }

    return {
      sample,
      reset() {
        previousSample = undefined;
        impulseCount = 0;
        firstImpulseAt = undefined;
        lastImpulseAt = undefined;
      },
    };
  }

  const shakeTrigger = { createShakeDetector };
  root.ShakeTrigger = shakeTrigger;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = shakeTrigger;
  }
})(globalThis);
