import test from 'node:test';
import assert from 'node:assert/strict';
// the bundle refers to the browser global `self` when loaded
globalThis.self ??= globalThis;
const { RxPhoto } = await import('../dist/brilliant-msg.es.js');

const fakeFrame = { registerDataResponseHandler() {}, unregisterDataResponseHandler() {} };
const packet = (rx, bytes) => rx.handleData(Uint8Array.from([0x08, ...bytes]));

// a header with the segment layout Frame's firmware sends (623 bytes)
function frameJpegHeader() {
    const header = [0xff, 0xd8];
    for (const [marker, length] of [[0xe0, 16], [0xdb, 67], [0xdb, 67], [0xc0, 17], [0xc4, 31],
                                    [0xc4, 31], [0xc4, 181], [0xc4, 181], [0xda, 12]]) {
        header.push(0xff, marker, length >> 8, length & 0xff, ...new Array(length - 2).fill(0));
    }
    return header;
}

test('the header of a damaged photo is not cached', async () => {
    const header = frameJpegHeader();
    assert.equal(header.length, 623);
    const body = new Array(900).fill(0x55);
    const good = [...header, ...body];
    const full = new RxPhoto({ upright: false, quality: 'HIGH', resolution: 720 });
    let queue = await full.attach(fakeFrame);

    // a packet lost from the header, a photo cut short, an empty photo
    for (const damaged of [[...good.slice(0, 240), ...good.slice(480)], good.slice(0, 300), []]) {
        packet(full, damaged);
        await queue.get();
        assert.equal(RxPhoto.hasJpegHeader('HIGH', 720), false);
    }

    // the next good photo supplies the header, and raw photos then work
    packet(full, good);
    await queue.get();
    assert.equal(RxPhoto.hasJpegHeader('HIGH', 720), true);

    const raw = new RxPhoto({ isRaw: true, upright: false, quality: 'HIGH', resolution: 720 });
    queue = await raw.attach(fakeFrame);
    packet(raw, body);
    assert.deepEqual(Array.from(await queue.get()), good);
});
