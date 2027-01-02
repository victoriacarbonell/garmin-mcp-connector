# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Before 1.0,
minor versions may include breaking changes.

## [Unreleased]

## [0.2.2] - 2027-01-02

### Fixed

- Requests no longer time out with clients that open a stream to listen for changes in the
  tool list. The list never changes, so the server no longer offers that stream.

## [0.2.1] - 2026-12-27

### Changed

- Strength sets name each exercise once, with its name from Garmin's FIT SDK, instead of a
  repeated category and a number.
- The documentation states that weight is in kilograms and that zero may mean body weight.

## [0.2.0] - 2026-12-27

The connector grows from 5 to 12 read-only tools.

### Added

- New tools: training summary, fitness metrics, activity laps (decoded from FIT files),
  intraday data, body composition, nutrition and health snapshots.
- More filters and sorting when listing activities.
- Water intake and warnings about missing data in health ranges.
- One automatic retry when Garmin's gateway returns 502, 503 or 504.

### Fixed

- Incomplete Body Battery readings by hour.

### Security

- Exact start and end coordinates of activities and the free-text notes of health snapshots
  are never returned.

[Unreleased]: https://github.com/victoriacarbonell/garmin-mcp-connector/compare/v0.2.2...HEAD
[0.2.2]: https://github.com/victoriacarbonell/garmin-mcp-connector/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/victoriacarbonell/garmin-mcp-connector/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/victoriacarbonell/garmin-mcp-connector/releases/tag/v0.2.0
