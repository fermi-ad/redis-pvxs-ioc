#include <cassert>
#include <cmath>
#include <iostream>
#include <limits>

#include <alarm.h>

#include "redis_pvxs_ioc/config.h"
#include "redis_pvxs_ioc/util.h"

using namespace redis_pvxs_ioc;

template<typename T>
void checkFloatingWrites() {
  using Limits = std::numeric_limits<T>;
  PVConfig pv;
  const auto rejects = [&](const auto& value) {
    try { applyInverseTransform(pv, value); }
    catch (const std::invalid_argument&) { return true; }
    return false;
  };
  const std::vector<T> finite{1, 17};
  for (const T invalid : {Limits::quiet_NaN(), Limits::infinity(), -Limits::infinity()}) {
    assert(!valuesEqual(T{17}, invalid) && !valuesEqual(invalid, T{17}));
    assert(!valuesEqual(invalid, invalid));
    const std::vector<T> mixed{1, invalid};
    assert(!valuesEqual(finite, mixed) && !valuesEqual(mixed, finite));
    assert(rejects(invalid) && rejects(mixed));
  }
  assert(valuesEqual(T{1}, T{1} + 8 * Limits::epsilon()));
  assert(!valuesEqual(T{1}, T{1} + 9 * Limits::epsilon()));
  assert(valuesEqual(T{0}, -T{0}));
  assert(valuesEqual(std::vector<T>{}, std::vector<T>{}));
  assert(!valuesEqual(finite, std::vector<T>{1}));
  pv.transform = LinearTransformConfig{0.5, 0};
  assert(rejects(Limits::max()) && rejects(std::vector<T>{1, -Limits::max()}));
  assert(applyInverseTransform(pv, finite) == (std::vector<T>{2, 34}));
  pv.transform = LinearTransformConfig{1, -Limits::max()};
  assert(rejects(Limits::max()));
  if constexpr (std::is_same_v<T, float>) {
    const double huge = std::numeric_limits<double>::max();
    pv.transform = LinearTransformConfig{huge, 0};
    assert(rejects(T{1}) && !std::isfinite(applyForwardTransform(pv, T{1})));
    pv.transform = LinearTransformConfig{1, -huge};
    assert(rejects(finite));
    pv.transform = LinearTransformConfig{1e-100, 0};
    assert(rejects(T{0}));
  }
}

int main() {
  checkFloatingWrites<float>();
  checkFloatingWrites<double>();
  PVConfig pv;
  pv.name = "test";
  pv.type = PrimitiveType::Float64;
  pv.shape = Shape::Scalar;
  pv.read.key = "rb";
  pv.metadata.description = "test pv";
  pv.metadata.units = "A";
  pv.metadata.precision = 3;
  pv.metadata.form = DisplayForm::Engineering;
  pv.metadata.display.low = 0.0;
  pv.metadata.display.high = 10.0;
  pv.metadata.control.low = 0.0;
  pv.metadata.control.high = 12.0;
  pv.alarms.lowWarning = 3.0;
  pv.alarms.highWarning = 7.0;
  pv.transform = LinearTransformConfig{2.0, 1.0};

  auto aliasOnlyChange = pv;
  aliasOnlyChange.aliases.push_back("EXTERNAL:test");
  assert(sameReaderTopology(pv, aliasOnlyChange));

  auto value = createInitialValue(pv);
  value["value"] = 5.0;

  assert(value["display.description"].as<std::string>() == "test pv");
  assert(value["display.units"].as<std::string>() == "A");
  assert(value["display.precision"].as<int32_t>() == 3);
  assert(value["display.form.index"].as<int32_t>() == 6);
  assert(value["valueAlarm.active"].as<bool>());

  const auto transformed = applyForwardTransform(pv, 2.0);
  const auto raw = applyInverseTransform(pv, transformed);
  assert(std::fabs(transformed - 5.0) < 1e-12);
  assert(std::fabs(raw - 2.0) < 1e-12);

  const auto warning = evaluateNumericAlarm(pv, 8.0, epicsAlarmNone);
  assert(warning.status == epicsAlarmHigh);
  assert(warning.severity == epicsSevMinor);

  pv.alarms.hysteresis = 0.5;
  const auto heldByHysteresis = evaluateNumericAlarm(pv, 6.6, warning.status);
  assert(heldByHysteresis.status == epicsAlarmHigh);
  assert(heldByHysteresis.severity == epicsSevMinor);

  const auto clear = evaluateNumericAlarm(pv, 6.4, warning.status);
  assert(clear.status == epicsAlarmNone);
  assert(clear.severity == epicsSevNone);

  pv.alarms.highAlarm = 9.0;
  pv.alarms.lowAlarm = 1.0;
  for (const double hysteresis : {0.0, 0.5}) {
    pv.alarms.hysteresis = hysteresis;
    const auto risingWarning = evaluateNumericAlarm(pv, 8., epicsAlarmNone);
    assert(evaluateNumericAlarm(pv, 10., risingWarning.status).severity == epicsSevMajor);
    const auto fallingWarning = evaluateNumericAlarm(pv, 2., epicsAlarmNone);
    assert(evaluateNumericAlarm(pv, 0., fallingWarning.status).severity == epicsSevMajor);
  }
  assert(evaluateNumericAlarm(pv, std::numeric_limits<double>::quiet_NaN(), epicsAlarmNone).severity == epicsSevInvalid);
  assert(evaluateNumericAlarm(pv, std::numeric_limits<double>::infinity(), epicsAlarmHigh).severity == epicsSevInvalid);

  std::cout << "model tests passed\n";
  return 0;
}
