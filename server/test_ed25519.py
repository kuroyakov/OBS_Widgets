"""server/ed25519.py の単体テスト (Issue #232 / RFC 8032 §7.1)。"""

from __future__ import annotations

import hashlib
import unittest

from server import ed25519


# RFC 8032 Section 7.1 (Test Vectors for Ed25519) 全 5 件の公開鍵・メッセージ・署名
RFC8032_SECTION_7_1_VECTORS = (
    (
        "TEST 1 (empty message)",
        bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"),
        b"",
        bytes.fromhex(
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
        ),
    ),
    (
        "TEST 2 (1-byte message)",
        bytes.fromhex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c"),
        bytes.fromhex("72"),
        bytes.fromhex(
            "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
            "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
        ),
    ),
    (
        "TEST 3 (2-byte message)",
        bytes.fromhex("fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025"),
        bytes.fromhex("af82"),
        bytes.fromhex(
            "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
            "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"
        ),
    ),
    (
        "TEST 1024 (1023-byte message)",
        bytes.fromhex("278117fc144c72340f67d0f2316e8386ceffbf2b2428c9c51fef7c597f1d426e"),
        bytes.fromhex(
            "08b8b2b733424243760fe426a4b54908632110a66c2f6591eabd3345e3e4eb98"
            "fa6e264bf09efe12ee50f8f54e9f77b1e355f6c50544e23fb1433ddf73be84d8"
            "79de7c0046dc4996d9e773f4bc9efe5738829adb26c81b37c93a1b270b20329d"
            "658675fc6ea534e0810a4432826bf58c941efb65d57a338bbd2e26640f89ffbc"
            "1a858efcb8550ee3a5e1998bd177e93a7363c344fe6b199ee5d02e82d522c4fe"
            "ba15452f80288a821a579116ec6dad2b3b310da903401aa62100ab5d1a36553e"
            "06203b33890cc9b832f79ef80560ccb9a39ce767967ed628c6ad573cb116dbef"
            "efd75499da96bd68a8a97b928a8bbc103b6621fcde2beca1231d206be6cd9ec7"
            "aff6f6c94fcd7204ed3455c68c83f4a41da4af2b74ef5c53f1d8ac70bdcb7ed1"
            "85ce81bd84359d44254d95629e9855a94a7c1958d1f8ada5d0532ed8a5aa3fb2"
            "d17ba70eb6248e594e1a2297acbbb39d502f1a8c6eb6f1ce22b3de1a1f40cc24"
            "554119a831a9aad6079cad88425de6bde1a9187ebb6092cf67bf2b13fd65f270"
            "88d78b7e883c8759d2c4f5c65adb7553878ad575f9fad878e80a0c9ba63bcbcc"
            "2732e69485bbc9c90bfbd62481d9089beccf80cfe2df16a2cf65bd92dd597b07"
            "07e0917af48bbb75fed413d238f5555a7a569d80c3414a8d0859dc65a46128ba"
            "b27af87a71314f318c782b23ebfe808b82b0ce26401d2e22f04d83d1255dc51a"
            "ddd3b75a2b1ae0784504df543af8969be3ea7082ff7fc9888c144da2af58429e"
            "c96031dbcad3dad9af0dcbaaaf268cb8fcffead94f3c7ca495e056a9b47acdb7"
            "51fb73e666c6c655ade8297297d07ad1ba5e43f1bca32301651339e22904cc8c"
            "42f58c30c04aafdb038dda0847dd988dcda6f3bfd15c4b4c4525004aa06eeff8"
            "ca61783aacec57fb3d1f92b0fe2fd1a85f6724517b65e614ad6808d6f6ee34df"
            "f7310fdc82aebfd904b01e1dc54b2927094b2db68d6f903b68401adebf5a7e08"
            "d78ff4ef5d63653a65040cf9bfd4aca7984a74d37145986780fc0b16ac451649"
            "de6188a7dbdf191f64b5fc5e2ab47b57f7f7276cd419c17a3ca8e1b939ae49e4"
            "88acba6b965610b5480109c8b17b80e1b7b750dfc7598d5d5011fd2dcc5600a3"
            "2ef5b52a1ecc820e308aa342721aac0943bf6686b64b2579376504ccc493d97e"
            "6aed3fb0f9cd71a43dd497f01f17c0e2cb3797aa2a2f256656168e6c496afc5f"
            "b93246f6b1116398a346f1a641f3b041e989f7914f90cc2c7fff357876e506b5"
            "0d334ba77c225bc307ba537152f3f1610e4eafe595f6d9d90d11faa933a15ef1"
            "369546868a7f3a45a96768d40fd9d03412c091c6315cf4fde7cb68606937380d"
            "b2eaaa707b4c4185c32eddcdd306705e4dc1ffc872eeee475a64dfac86aba41c"
            "0618983f8741c5ef68d3a101e8a3b8cac60c905c15fc910840b94c00a0b9d0"
        ),
        bytes.fromhex(
            "0aab4c900501b3e24d7cdf4663326a3a87df5e4843b2cbdb67cbf6e460fec350"
            "aa5371b1508f9f4528ecea23c436d94b5e8fcd4f681e30a6ac00a9704a188a03"
        ),
    ),
    (
        "TEST SHA(abc)",
        bytes.fromhex("ec172b93ad5e563bf4932c70e1245034c35467ef2efd4d64ebf819683467e2bf"),
        hashlib.sha512(b"abc").digest(),
        bytes.fromhex(
            "dc2a4459e7369633a52b1bf277839a00201009a3efbf3ecb69bea2186c26b589"
            "09351fc9ac90b3ecfdfbc7c66431e0303dca179c138ac17ad9bef1177331a704"
        ),
    ),
)


class TestEd25519Verify(unittest.TestCase):
    def test_rfc8032_section_7_1_all_vectors_pass(self):
        self.assertEqual(len(RFC8032_SECTION_7_1_VECTORS), 5)
        for name, pk, msg, sig in RFC8032_SECTION_7_1_VECTORS:
            with self.subTest(vector=name):
                self.assertEqual(len(pk), 32)
                self.assertEqual(len(sig), 64)
                self.assertTrue(ed25519.verify_ed25519(msg, sig, pk))

    def test_one_bit_tampering_rejected(self):
        _, pk, msg, sig = RFC8032_SECTION_7_1_VECTORS[2]  # TEST 3 (2-byte message)
        self.assertTrue(ed25519.verify_ed25519(msg, sig, pk))

        # メッセージ 1bit 改ざん
        bad_msg = bytes([msg[0] ^ 0x01]) + msg[1:]
        self.assertFalse(ed25519.verify_ed25519(bad_msg, sig, pk))
        self.assertFalse(ed25519.verify_ed25519(msg + b"\x00", sig, pk))

        # 署名 R 部 1bit 改ざん
        bad_r = bytes([sig[0] ^ 0x01]) + sig[1:]
        self.assertFalse(ed25519.verify_ed25519(msg, bad_r, pk))

        # 署名 S 部 1bit 改ざん
        bad_s = sig[:32] + bytes([sig[32] ^ 0x01]) + sig[33:]
        self.assertFalse(ed25519.verify_ed25519(msg, bad_s, pk))

        # 公開鍵 1bit 改ざん
        bad_pk = bytes([pk[0] ^ 0x01]) + pk[1:]
        self.assertFalse(ed25519.verify_ed25519(msg, sig, bad_pk))

    def test_rejects_malleable_s_ge_l(self):
        _, pk, msg, sig = RFC8032_SECTION_7_1_VECTORS[0]
        r_bytes = sig[:32]
        s_val = int.from_bytes(sig[32:], "little")
        self.assertLess(s_val, ed25519._L)

        # S + L は群方程式 [S+L]B == [S]B を満たすが RFC 8032 §5.1.7 で厳格拒否必須
        malleated_s = (s_val + ed25519._L).to_bytes(32, "little")
        self.assertFalse(ed25519.verify_ed25519(msg, r_bytes + malleated_s, pk))

        # S == L
        s_eq_l = ed25519._L.to_bytes(32, "little")
        self.assertFalse(ed25519.verify_ed25519(msg, r_bytes + s_eq_l, pk))

        # S == 2^256 - 1
        s_max = (b"\xff" * 32)
        self.assertFalse(ed25519.verify_ed25519(msg, r_bytes + s_max, pk))

    def test_rejects_non_canonical_point_encodings(self):
        _, valid_pk, msg, valid_sig = RFC8032_SECTION_7_1_VECTORS[0]

        # 1. y >= p (y == p, y == p + 1, y == 2^255 - 1)
        for bad_y in (ed25519._P, ed25519._P + 1, (1 << 255) - 1):
            for sign in (0, 1):
                enc = (bad_y | (sign << 255)).to_bytes(32, "little")
                self.assertIsNone(ed25519._point_decompress(enc))
                self.assertFalse(ed25519.verify_ed25519(msg, valid_sig, enc))
                self.assertFalse(ed25519.verify_ed25519(msg, enc + valid_sig[32:], valid_pk))

        # 2. x == 0 かつ符号ビット 1 の非正規表現 (y = 1 と y = p - 1)
        for y_zero_x in (1, ed25519._P - 1):
            canonical = y_zero_x.to_bytes(32, "little")
            non_canonical = (y_zero_x | (1 << 255)).to_bytes(32, "little")
            self.assertIsNotNone(ed25519._point_decompress(canonical))
            self.assertIsNone(ed25519._point_decompress(non_canonical))
            self.assertFalse(ed25519.verify_ed25519(msg, valid_sig, non_canonical))
            self.assertFalse(ed25519.verify_ed25519(msg, non_canonical + valid_sig[32:], valid_pk))

        # 3. 曲線外の点 (u / v が平方非剰余となる y)
        off_curve = None
        for cand_y in range(2, 100):
            enc = cand_y.to_bytes(32, "little")
            if ed25519._point_decompress(enc) is None:
                off_curve = enc
                break
        self.assertIsNotNone(off_curve)
        self.assertFalse(ed25519.verify_ed25519(msg, valid_sig, off_curve))
        self.assertFalse(ed25519.verify_ed25519(msg, off_curve + valid_sig[32:], valid_pk))

    def test_rejects_small_order_public_keys(self):
        # 単位元 (0, 1) および位数 2 の点 (0, p-1) による自明な偽造 (R=O, S=0) を拒否
        identity_enc = (1).to_bytes(32, "little")
        order2_enc = (ed25519._P - 1).to_bytes(32, "little")
        zero_s = b"\x00" * 32
        self.assertFalse(ed25519.verify_ed25519(b"anything", identity_enc + zero_s, identity_enc))
        self.assertFalse(ed25519.verify_ed25519(b"anything", identity_enc + zero_s, order2_enc))

    def test_rejects_invalid_lengths_and_types(self):
        _, pk, msg, sig = RFC8032_SECTION_7_1_VECTORS[0]
        for bad_pk in (b"", pk[:-1], pk + b"\x00"):
            self.assertFalse(ed25519.verify_ed25519(msg, sig, bad_pk))
        for bad_sig in (b"", sig[:-1], sig + b"\x00"):
            self.assertFalse(ed25519.verify_ed25519(msg, bad_sig, pk))
        self.assertFalse(ed25519.verify_ed25519("str", sig, pk))  # type: ignore[arg-type]
        self.assertFalse(ed25519.verify_ed25519(msg, "str", pk))  # type: ignore[arg-type]
        self.assertFalse(ed25519.verify_ed25519(msg, sig, None))  # type: ignore[arg-type]

    def test_module_is_verify_only_without_signing_api(self):
        public_names = [n for n in dir(ed25519) if not n.startswith("_")]
        self.assertNotIn("sign", public_names)
        self.assertNotIn("sign_ed25519", public_names)
        self.assertNotIn("keygen", public_names)


if __name__ == "__main__":
    unittest.main()
