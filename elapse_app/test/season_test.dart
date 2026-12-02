import 'dart:convert';

import 'package:elapse_app/classes/Filters/season.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  final bundled = seasons;

  setUp(() => seasons = bundled);

  test('empty or malformed JSON keeps bundled seasons', () {
    loadSeasons('');
    expect(identical(seasons, bundled), isTrue);
    loadSeasons('not json');
    expect(identical(seasons, bundled), isTrue);
  });

  test('list missing a bundled season is rejected', () {
    loadSeasons(jsonEncode(bundled.skip(1).map((e) => e.toJson()).toList()));
    expect(identical(seasons, bundled), isTrue);
  });

  test('new season is added, sorted first, malformed entries skipped', () {
    final remote = [
      ...bundled.map((e) => e.toJson()),
      {"vrcId": 999, "vexUId": null, "name": "2027-2028 Test", "programID": 1, "startYear": 2027, "endYear": 2028},
      {"vrcId": "bad"},
    ];
    loadSeasons(jsonEncode(remote));
    expect(seasons.length, bundled.length + 1);
    expect(seasons[0].vrcId, 999);
    expect(seasons[0].vexUId, isNull);
    expect(seasons[1], bundled[0]);
  });
}
