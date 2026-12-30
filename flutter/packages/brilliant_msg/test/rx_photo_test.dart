import 'package:brilliant_msg/rx/photo.dart';
import 'package:flutter_test/flutter_test.dart';

/// A header with the segment layout Frame's firmware sends (623 bytes)
List<int> frameJpegHeader() => [
      0xff, 0xd8,
      for (final (marker, length) in [
        (0xe0, 16), (0xdb, 67), (0xdb, 67), (0xc0, 17), (0xc4, 31),
        (0xc4, 31), (0xc4, 181), (0xc4, 181), (0xda, 12)
      ]) ...[0xff, marker, length >> 8, length & 0xff, ...List.filled(length - 2, 0)]
    ];

Future<List<int>> receive(List<int> image, {bool isRaw = false}) =>
    RxPhoto(quality: 'HIGH', resolution: 720, upright: false, isRaw: isRaw)
        .attach(Stream.value([0x08, ...image]))
        .first
        .timeout(const Duration(seconds: 2));

void main() {
  setUp(RxPhoto.jpegHeaderMap.clear);

  final header = frameJpegHeader();
  final body = List.filled(900, 0x55);
  final good = [...header, ...body];

  final damagedPhotos = {
    'a photo with a packet lost from the header': [...good.take(240), ...good.skip(480)],
    'a photo cut short': good.sublist(0, 300),
    'an empty photo': <int>[],
  };
  damagedPhotos.forEach((name, damaged) {
    test('the header of $name is not cached', () async {
      expect(header.length, 623);
      await receive(damaged);
      expect(RxPhoto.hasJpegHeader('HIGH', 720), isFalse);

      // the next good photo supplies the header, and raw photos then work
      await receive(good);
      expect(RxPhoto.hasJpegHeader('HIGH', 720), isTrue);
      expect(await receive(body, isRaw: true), good);
    });
  });
}
