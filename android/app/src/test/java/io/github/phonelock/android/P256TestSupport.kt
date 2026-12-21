package io.github.phonelock.android

import java.math.BigInteger
import java.security.AlgorithmParameters
import java.security.KeyFactory
import java.security.interfaces.ECPrivateKey
import java.security.interfaces.ECPublicKey
import java.security.spec.ECFieldFp
import java.security.spec.ECGenParameterSpec
import java.security.spec.ECParameterSpec
import java.security.spec.ECPoint
import java.security.spec.ECPrivateKeySpec
import java.security.spec.ECPublicKeySpec

/** Test-only P-256 scalar multiplication so vector private scalars can be checked end to end. */
object P256TestSupport {
    private val params: ECParameterSpec = AlgorithmParameters.getInstance("EC").run {
        init(ECGenParameterSpec("secp256r1"))
        getParameterSpec(ECParameterSpec::class.java)
    }
    private val p: BigInteger = (params.curve.field as ECFieldFp).p
    private val a: BigInteger = params.curve.a

    fun privateKey(scalar: BigInteger): ECPrivateKey =
        KeyFactory.getInstance("EC").generatePrivate(ECPrivateKeySpec(scalar, params)) as ECPrivateKey

    fun publicKey(scalar: BigInteger): ECPublicKey {
        val point = scalarMultiply(params.generator, scalar)
            ?: error("scalar produced the point at infinity")
        return KeyFactory.getInstance("EC")
            .generatePublic(ECPublicKeySpec(point, params)) as ECPublicKey
    }

    private fun scalarMultiply(base: ECPoint, scalar: BigInteger): ECPoint? {
        var result: ECPoint? = null
        var addend: ECPoint? = base
        var k = scalar
        while (k.signum() > 0) {
            if (k.testBit(0)) result = add(result, addend)
            addend = add(addend, addend)
            k = k.shiftRight(1)
        }
        return result
    }

    private fun add(left: ECPoint?, right: ECPoint?): ECPoint? {
        if (left == null) return right
        if (right == null) return left
        val x1 = left.affineX
        val y1 = left.affineY
        val x2 = right.affineX
        val y2 = right.affineY
        if (x1 == x2) {
            if (y1 != y2 || y1.signum() == 0) return null
            val lambda = (x1.multiply(x1).multiply(BigInteger.valueOf(3)).add(a))
                .multiply(y1.multiply(BigInteger.valueOf(2)).modInverse(p))
                .mod(p)
            val x3 = lambda.multiply(lambda).subtract(x1.multiply(BigInteger.valueOf(2))).mod(p)
            val y3 = lambda.multiply(x1.subtract(x3)).subtract(y1).mod(p)
            return ECPoint(x3, y3)
        }
        val lambda = (y2.subtract(y1)).multiply(x2.subtract(x1).modInverse(p)).mod(p)
        val x3 = lambda.multiply(lambda).subtract(x1).subtract(x2).mod(p)
        val y3 = lambda.multiply(x1.subtract(x3)).subtract(y1).mod(p)
        return ECPoint(x3, y3)
    }
}
