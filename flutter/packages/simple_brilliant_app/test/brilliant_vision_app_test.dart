import 'dart:async';
import 'dart:typed_data';

import 'package:brilliant_ble/brilliant_device.dart';
import 'package:brilliant_msg/rx/click.dart';
import 'package:brilliant_msg/rx/photo.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:simple_brilliant_app/brilliant_vision_app.dart';
import 'package:simple_brilliant_app/simple_brilliant_app.dart';

/// A header with the segment layout Frame's firmware sends (623 bytes)
List<int> frameJpegHeader() => [
      0xff, 0xd8,
      for (final (marker, length) in [
        (0xe0, 16), (0xdb, 67), (0xdb, 67), (0xc0, 17), (0xc4, 31),
        (0xc4, 31), (0xc4, 181), (0xc4, 181), (0xda, 12)
      ]) ...[0xff, marker, length >> 8, length & 0xff, ...List.filled(length - 2, 0)]
    ];

final photo = [...frameJpegHeader(), ...List.filled(900, 0x55)];

/// Answers capture requests as Frame does: without the header if raw is set
class FakeFrame implements BrilliantDevice {
  final _data = StreamController<List<int>>.broadcast();

  @override
  Stream<List<int>> get dataResponse => _data.stream;

  @override
  Future<void> sendMessage(int msgCode, Uint8List payload, {bool awaitBtResponse = true}) async {
    if (msgCode == 0x0d) {
      final raw = payload[5] > 0;
      Timer(const Duration(milliseconds: 10), () => _data.add([0x08, ...raw ? photo.sublist(623) : photo]));
    }
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

class VisionApp extends StatefulWidget {
  const VisionApp({super.key});

  @override
  State<VisionApp> createState() => VisionAppState();
}

class VisionAppState extends State<VisionApp> with SimpleFrameAppState, BrilliantVisionAppState {
  @override
  Future<void> onRun() async {}
  @override
  Future<void> onCancel() async {}
  @override
  Future<void> onTap(int taps) async {}
  @override
  Future<void> onClick(ClickType type) async {}
  @override
  Widget build(BuildContext context) => const SizedBox();
}

void main() {
  test('every capture() at the same settings returns a full JPEG', () async {
    RxPhoto.jpegHeaderMap.clear();
    final app = VisionAppState()..frame = FakeFrame();

    for (var i = 0; i < 3; i++) {
      final (image, _) = await app.capture();
      expect(image, photo, reason: 'photo ${i + 1}');
    }
  });
}
