/* Kiểm hàm thuần của static/date-vn.js bằng node.
 * Chạy: node tests/date_vn_node_test.js  (pytest cũng gọi file này nếu có node) */
"use strict";
const assert = require("assert");
const path = require("path");
const DateVN = require(path.join(__dirname, "..", "static", "date-vn.js"));

// ISO -> hiển thị VN
assert.strictEqual(DateVN.toDisplay("2026-10-20"), "20/10/2026");
assert.strictEqual(DateVN.toDisplay("2024-02-29"), "29/02/2024");
assert.strictEqual(DateVN.toDisplay(""), "");
assert.strictEqual(DateVN.toDisplay("20/10/2026"), "20/10/2026"); // không phải ISO -> giữ nguyên
assert.strictEqual(DateVN.toDisplay("2026-02-29"), "2026-02-29"); // ISO nhưng ngày không thật -> giữ nguyên

// VN -> ISO
assert.strictEqual(DateVN.toISO("20/10/2026"), "2026-10-20");
assert.strictEqual(DateVN.toISO("2026-10-20"), "2026-10-20"); // idempotent
assert.strictEqual(DateVN.toISO("2/3/2026"), "2026-03-02");   // không số 0 đầu
assert.strictEqual(DateVN.toISO(""), "");
assert.strictEqual(DateVN.toISO("29/02/2024"), "2024-02-29"); // năm nhuận: hợp lệ
assert.strictEqual(DateVN.toISO("29/02/2026"), null);         // 2026 không nhuận
assert.strictEqual(DateVN.toISO("31/04/2026"), null);         // tháng 4 có 30 ngày
assert.strictEqual(DateVN.toISO("32/13/2026"), null);
assert.strictEqual(DateVN.toISO("20/10/26"), null);           // năm phải 4 số
assert.strictEqual(DateVN.toISO("abc"), null);

// Mặt nạ gõ tay theo từng phần ngày/tháng/năm
assert.strictEqual(DateVN.maskDateValue("18122026"), "18/12/2026"); // gõ 8 số liên tục
assert.strictEqual(DateVN.maskDateValue("18/12/2026"), "18/12/2026"); // dán có dấu /
assert.strictEqual(DateVN.maskDateValue("2/3/2026"), "2/3/2026"); // sửa dở: giữ nguyên phần
assert.strictEqual(DateVN.maskDateValue("2/12/2026"), "2/12/2026"); // xóa 1 số ở ngày, tháng/năm không xô lệch
assert.strictEqual(DateVN.maskDateValue("20/1/2026"), "20/1/2026");
assert.strictEqual(DateVN.maskDateValue("20/122"), "20/12/2"); // gõ liên tục qua dấu /
assert.strictEqual(DateVN.maskDateValue("32/13/2026"), "32/13/2026"); // ngày sai: không lặng lẽ đổi
assert.strictEqual(DateVN.toISO(DateVN.maskDateValue("32/13/2026")), null);

// Ghi đè số trong phần đã đầy (sửa một phần, phần còn lại nguyên vẹn)
assert.deepStrictEqual(DateVN.overwriteDateDigit("20/12/2026", 0, "1"),
                       { value: "10/12/2026", caret: 1 });
assert.deepStrictEqual(DateVN.overwriteDateDigit("20/12/2026", 1, "8"),
                       { value: "28/12/2026", caret: 3 }); // con trỏ nhảy qua dấu /
assert.deepStrictEqual(DateVN.overwriteDateDigit("20/12/2026", 2, "0"),
                       { value: "20/02/2026", caret: 4 }); // cuối phần ngày -> đầu phần tháng
assert.strictEqual(DateVN.overwriteDateDigit("20/1/2026", 3, "2"), null); // phần chưa đầy: chèn thường

// Backspace/Delete tại dấu / không kẹt, không xô lệch
assert.deepStrictEqual(DateVN.deleteAtDateSeparator("20/12/2026", 3, -1),
                       { value: "2/12/2026", caret: 1 });
assert.deepStrictEqual(DateVN.deleteAtDateSeparator("20/12/2026", 6, -1),
                       { value: "20/1/2026", caret: 4 });
assert.deepStrictEqual(DateVN.deleteAtDateSeparator("20/12/2026", 2, 1),
                       { value: "20/2/2026", caret: 3 });

// Gõ dấu / sau phần 1 số tự thêm 0 (gõ tay "2/3/2026")
assert.deepStrictEqual(DateVN.slashDateSegment("2", 1),
                       { value: "02/", caret: 3 });
assert.deepStrictEqual(DateVN.slashDateSegment("02/3", 4),
                       { value: "02/03/", caret: 6 });

// Cộng/trừ ngày cho nút −1/+1 ngày
assert.strictEqual(DateVN.addDays("2026-12-20", -1), "2026-12-19");
assert.strictEqual(DateVN.addDays("2026-12-31", 1), "2027-01-01");
assert.strictEqual(DateVN.addDays("2026-03-01", -1), "2026-02-28");
assert.strictEqual(DateVN.addDays("2024-02-28", 1), "2024-02-29");
assert.strictEqual(DateVN.addDays("32/13/2026", 1), null);
assert.strictEqual(DateVN.todayISO(new Date(2026, 11, 20, 0, 30)), "2026-12-20");

// Giờ HH:MM 24h
assert.strictEqual(DateVN.normTime("9:05"), "09:05");
assert.strictEqual(DateVN.normTime("23:59"), "23:59");
assert.strictEqual(DateVN.normTime("00:00"), "00:00");
assert.strictEqual(DateVN.normTime(""), "");
assert.strictEqual(DateVN.normTime("24:00"), null);
assert.strictEqual(DateVN.normTime("12:60"), null);
assert.strictEqual(DateVN.isValidTime("08:30"), true);
assert.strictEqual(DateVN.isValidTime("8:30"), true);
assert.strictEqual(DateVN.isValidTime("25:00"), false);

console.log("date-vn node tests: ALL PASS");
