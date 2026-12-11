#include "citylens/bytetrack_dt.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <stdexcept>

namespace citylens::advanced_vision {
namespace {

constexpr double kChi2_2dof_99 = 9.21;
constexpr double kGatedMaxCost = 1.1 + 1e-6;
constexpr double kInf = std::numeric_limits<double>::infinity();
constexpr double kBig = 1e6;

int group(ClassId c) {
    switch (c) {
        case ClassId::person: return 0;
        case ClassId::car:
        case ClassId::bus:
        case ClassId::truck: return 1;
        case ClassId::bicycle:
        case ClassId::motorcycle: return 2;
        default: return 3;
    }
}

float iou(const Detection& a, const Detection& b) {
    const float w = std::max(0.f, std::min(a.x1, b.x1) - std::max(a.x0, b.x0));
    const float h = std::max(0.f, std::min(a.y1, b.y1) - std::max(a.y0, b.y0));
    const float i = w * h;
    const float aa = std::max(0.f, a.x1 - a.x0) * std::max(0.f, a.y1 - a.y0);
    const float ab = std::max(0.f, b.x1 - b.x0) * std::max(0.f, b.y1 - b.y0);
    return i / std::max(aa + ab - i, 1e-9f);
}

// small dense linear algebra (row-major)
template <int R, int K, int C>
std::array<double, R * C> mul(const std::array<double, R * K>& a, const std::array<double, K * C>& b) {
    std::array<double, R * C> o{};
    for (int i = 0; i < R; ++i)
        for (int k = 0; k < K; ++k)
            for (int j = 0; j < C; ++j) o[i * C + j] += a[i * K + k] * b[k * C + j];
    return o;
}
template <int R, int C>
std::array<double, C * R> tr(const std::array<double, R * C>& a) {
    std::array<double, C * R> o{};
    for (int i = 0; i < R; ++i)
        for (int j = 0; j < C; ++j) o[j * R + i] = a[i * C + j];
    return o;
}
template <int N>
std::array<double, N * N> inv(std::array<double, N * N> a) {  // Gauss-Jordan with partial pivoting
    std::array<double, N * N> o{};
    for (int i = 0; i < N; ++i) o[i * N + i] = 1;
    for (int c = 0; c < N; ++c) {
        int p = c;
        for (int r = c + 1; r < N; ++r)
            if (std::abs(a[r * N + c]) > std::abs(a[p * N + c])) p = r;
        if (std::abs(a[p * N + c]) < 1e-300) throw std::runtime_error("singular matrix in Kalman update");
        for (int j = 0; j < N; ++j) std::swap(a[c * N + j], a[p * N + j]), std::swap(o[c * N + j], o[p * N + j]);
        const double d = a[c * N + c];
        for (int j = 0; j < N; ++j) a[c * N + j] /= d, o[c * N + j] /= d;
        for (int r = 0; r < N; ++r) {
            if (r == c) continue;
            const double f = a[r * N + c];
            for (int j = 0; j < N; ++j) a[r * N + j] -= f * a[c * N + j], o[r * N + j] -= f * o[c * N + j];
        }
    }
    return o;
}

struct Assign {
    std::vector<std::pair<int, int>> pairs;
    std::vector<int> um_rows, um_cols;
};

Assign assign(const std::vector<double>& cost, int rows, int cols, double max_cost) {
    Assign a;
    if (rows == 0 || cols == 0) {
        for (int i = 0; i < rows; ++i) a.um_rows.push_back(i);
        for (int j = 0; j < cols; ++j) a.um_cols.push_back(j);
        return a;
    }
    std::vector<double> c(cost.size());
    for (std::size_t i = 0; i < c.size(); ++i) c[i] = std::isfinite(cost[i]) ? cost[i] : kBig;
    const auto col_of = linear_assignment(c, rows, cols);
    std::vector<bool> used_c(cols, false);
    for (int i = 0; i < rows; ++i) {
        const int j = col_of[i];
        if (j >= 0 && c[i * cols + j] <= max_cost) {
            a.pairs.emplace_back(i, j);
            used_c[j] = true;
        } else {
            a.um_rows.push_back(i);
        }
    }
    for (int j = 0; j < cols; ++j)
        if (!used_c[j]) a.um_cols.push_back(j);
    return a;
}

}  // namespace

// Hungarian algorithm with potentials (e-maxx formulation), O(n^2 m) for n <= m.
std::vector<int> linear_assignment(const std::vector<double>& cost, int rows, int cols) {
    const bool transposed = rows > cols;
    const int n = transposed ? cols : rows, m = transposed ? rows : cols;
    auto at = [&](int i, int j) { return transposed ? cost[(j - 1) * cols + (i - 1)] : cost[(i - 1) * cols + (j - 1)]; };
    std::vector<double> u(n + 1), v(m + 1);
    std::vector<int> p(m + 1), way(m + 1);
    for (int i = 1; i <= n; ++i) {
        p[0] = i;
        int j0 = 0;
        std::vector<double> minv(m + 1, kInf);
        std::vector<bool> used(m + 1, false);
        do {
            used[j0] = true;
            const int i0 = p[j0];
            double delta = kInf;
            int j1 = 0;
            for (int j = 1; j <= m; ++j)
                if (!used[j]) {
                    const double cur = at(i0, j) - u[i0] - v[j];
                    if (cur < minv[j]) minv[j] = cur, way[j] = j0;
                    if (minv[j] < delta) delta = minv[j], j1 = j;
                }
            for (int j = 0; j <= m; ++j)
                if (used[j]) u[p[j]] += delta, v[j] -= delta;
                else minv[j] -= delta;
            j0 = j1;
        } while (p[j0] != 0);
        do {
            const int j1 = way[j0];
            p[j0] = p[j1];
            j0 = j1;
        } while (j0);
    }
    std::vector<int> col_of(rows, -1);
    for (int j = 1; j <= m; ++j)
        if (p[j]) {
            if (transposed) col_of[j - 1] = p[j] - 1;
            else col_of[p[j] - 1] = j - 1;
        }
    return col_of;
}

ClassId ByteTrackDt::Track::cls() const {
    return static_cast<ClassId>(std::distance(votes.begin(), std::max_element(votes.begin(), votes.end())));
}

void ByteTrackDt::predict(Track& t, double dt) const {
    dt = std::max(dt, 1e-3);
    Mat8 F{};
    for (int i = 0; i < 8; ++i) F[i * 8 + i] = 1;
    for (int i = 0; i < 4; ++i) F[i * 8 + i + 4] = dt;
    const double h = std::max(t.x[3], 4.0);
    const double q = std::pow(cfg_.accel_rel * h, 2);
    const double qs[4] = {1.0, 1.0, 0.1, 0.1};
    Mat8 Q{};
    for (int i = 0; i < 4; ++i) {
        Q[i * 8 + i] = q * qs[i] * std::pow(dt, 4) / 4;
        Q[i * 8 + i + 4] = Q[(i + 4) * 8 + i] = q * qs[i] * std::pow(dt, 3) / 2;
        Q[(i + 4) * 8 + i + 4] = q * qs[i] * dt * dt;
    }
    Vec8 x{};
    for (int i = 0; i < 8; ++i)
        for (int k = 0; k < 8; ++k) x[i] += F[i * 8 + k] * t.x[k];
    x[2] = std::max(x[2], 1.0);
    x[3] = std::max(x[3], 1.0);
    t.x = x;
    const auto FP = mul<8, 8, 8>(F, t.P);
    t.P = mul<8, 8, 8>(FP, tr<8, 8>(F));
    for (int i = 0; i < 64; ++i) t.P[i] += Q[i];
}

void ByteTrackDt::kf_update(Track& t, const Detection& d) const {
    const double z[4] = {(d.x0 + d.x1) / 2.0, (d.y0 + d.y1) / 2.0, static_cast<double>(d.x1 - d.x0), static_cast<double>(d.y1 - d.y0)};
    const double h = std::max(t.x[3], 4.0);
    const double r0 = std::pow(cfg_.meas_rel * h, 2), r1 = std::pow(2 * cfg_.meas_rel * h, 2);
    std::array<double, 16> S{};
    for (int i = 0; i < 4; ++i)
        for (int j = 0; j < 4; ++j) S[i * 4 + j] = t.P[i * 8 + j];
    S[0] += r0, S[5] += r0, S[10] += r1, S[15] += r1;
    const auto Si = inv<4>(S);
    std::array<double, 32> PHt{};  // P H^T = first 4 columns of P (8x4)
    for (int i = 0; i < 8; ++i)
        for (int j = 0; j < 4; ++j) PHt[i * 4 + j] = t.P[i * 8 + j];
    const auto K = mul<8, 4, 4>(PHt, Si);
    double y[4];
    for (int i = 0; i < 4; ++i) y[i] = z[i] - t.x[i];
    for (int i = 0; i < 8; ++i)
        for (int j = 0; j < 4; ++j) t.x[i] += K[i * 4 + j] * y[j];
    Mat8 IKH{};
    for (int i = 0; i < 8; ++i) IKH[i * 8 + i] = 1;
    for (int i = 0; i < 8; ++i)
        for (int j = 0; j < 4; ++j) IKH[i * 8 + j] -= K[i * 4 + j];
    t.P = mul<8, 8, 8>(IKH, t.P);
}

double ByteTrackDt::maha_center(const Track& t, float cx, float cy) const {
    const double h = std::max(t.x[3], 4.0);
    const double r0 = std::pow(cfg_.meas_rel * h, 2);
    const std::array<double, 4> S{t.P[0] + r0, t.P[1], t.P[8], t.P[9] + r0};
    const auto Si = inv<2>(S);
    const double dx = cx - t.x[0], dy = cy - t.x[1];
    return dx * (Si[0] * dx + Si[1] * dy) + dy * (Si[2] * dx + Si[3] * dy);
}

Detection ByteTrackDt::kf_box(const Track& t) {
    const double cx = t.x[0], cy = t.x[1], w = t.x[2], h = t.x[3];
    return {static_cast<float>(cx - w / 2), static_cast<float>(cy - h / 2), static_cast<float>(cx + w / 2),
            static_cast<float>(cy + h / 2), 0.f, ClassId::other};
}

std::vector<double> ByteTrackDt::cost(const std::vector<Track*>& trk, const std::vector<const Detection*>& d, bool use_last,
                                      double now) const {
    const int R = static_cast<int>(trk.size()), C = static_cast<int>(d.size());
    std::vector<double> c(static_cast<std::size_t>(R) * C, 0.0);
    for (int i = 0; i < R; ++i) {
        const Detection tb = use_last ? trk[i]->last : kf_box(*trk[i]);
        const int g = group(trk[i]->cls());
        const Detection& lb = trk[i]->last;
        const double lh = std::max(static_cast<double>(lb.y1 - lb.y0), 4.0);
        double gap = std::max(now - trk[i]->last_t, 0.0);
        if (cfg_.max_reach_gap_s >= 0) gap = std::min(gap, cfg_.max_reach_gap_s);
        const double reach = lh * (cfg_.max_jump_rel + cfg_.max_speed_rel * gap);
        const float lcx = (lb.x0 + lb.x1) / 2, lcy = (lb.y0 + lb.y1) / 2;
        for (int j = 0; j < C; ++j) {
            const double io = iou(tb, *d[j]);
            double v = 1.0 - io;
            if (!use_last) {
                const float cx = (d[j]->x0 + d[j]->x1) / 2, cy = (d[j]->y0 + d[j]->y1) / 2;
                const double m = maha_center(*trk[i], cx, cy);
                const bool ok = (io >= cfg_.match_iou_min || m < kChi2_2dof_99) &&
                                std::hypot(static_cast<double>(cx - lcx), static_cast<double>(cy - lcy)) <= reach;
                v += 0.1 * std::min(m / kChi2_2dof_99, 1.0);
                if (!ok) v = kInf;
            }
            if (g != group(d[j]->cls)) v = kInf;
            c[static_cast<std::size_t>(i) * C + j] = v;
        }
    }
    return c;
}

void ByteTrackDt::apply(Track& t, const Detection& d, double now) {
    kf_update(t, d);
    t.last = d;
    t.last_t = now;
    t.score = d.score;
    t.votes[static_cast<int>(d.cls)] += d.score;
    t.hits += 1;
    if (!t.confirmed && t.hits >= cfg_.confirm_hits) t.confirmed = true;
}

std::vector<TrackOut> ByteTrackDt::update(const std::vector<Detection>& dets, double now) {
    const double dt = has_t_ ? now - t_ : 0.0;
    if (dt < 0) throw std::invalid_argument("timestamps must be non-decreasing within a session");
    has_t_ = true;
    t_ = now;
    for (auto& t : tracks_) predict(t, dt);

    std::vector<const Detection*> hi, lo;
    for (const auto& d : dets) {
        if (d.score >= cfg_.high_thr) hi.push_back(&d);
        else if (d.score >= cfg_.low_thr) lo.push_back(&d);
    }
    std::vector<Track*> active, fresh;
    for (auto& t : tracks_) (t.confirmed ? active : fresh).push_back(&t);

    // 1) confirmed <-> high (IoU + Mahalanobis gating)
    auto a1 = assign(cost(active, hi, false, now), static_cast<int>(active.size()), static_cast<int>(hi.size()), kGatedMaxCost);
    for (auto [i, j] : a1.pairs) apply(*active[i], *hi[j], now);
    std::vector<const Detection*> rest_hi;
    for (int j : a1.um_cols) rest_hi.push_back(hi[j]);
    std::vector<Track*> rem;
    for (int i : a1.um_rows) rem.push_back(active[i]);

    // 2) remaining <-> low-confidence detections
    auto c2 = cost(rem, lo, false, now);
    for (auto& v : c2)
        if (v > 1.0 - cfg_.low_match_iou) v = kInf;
    auto a2 = assign(c2, static_cast<int>(rem.size()), static_cast<int>(lo.size()), 1.0 - cfg_.low_match_iou);
    for (auto [i, j] : a2.pairs) apply(*rem[i], *lo[j], now);
    std::vector<Track*> rem2;
    for (int i : a2.um_rows) rem2.push_back(rem[i]);

    // 3) observation-centric recovery against the last real box
    auto a3 = assign(cost(rem2, rest_hi, true, now), static_cast<int>(rem2.size()), static_cast<int>(rest_hi.size()), 1.0 - cfg_.recover_iou);
    for (auto [i, j] : a3.pairs) apply(*rem2[i], *rest_hi[j], now);
    std::vector<const Detection*> rest2;
    for (int j : a3.um_cols) rest2.push_back(rest_hi[j]);

    // 4) unconfirmed <-> remaining high
    auto a4 = assign(cost(fresh, rest2, false, now), static_cast<int>(fresh.size()), static_cast<int>(rest2.size()), kGatedMaxCost);
    for (auto [i, j] : a4.pairs) apply(*fresh[i], *rest2[j], now);
    std::vector<const Detection*> births;
    for (int j : a4.um_cols) births.push_back(rest2[j]);

    // 5) births (pointers above are invalidated by push_back, so they are not used after this)
    for (const Detection* d : births) {
        if (d->score < cfg_.new_track_thr) continue;
        Track t;
        t.id = next_id_++;
        const double w = d->x1 - d->x0, h = d->y1 - d->y0;
        t.x = {(d->x0 + d->x1) / 2.0, (d->y0 + d->y1) / 2.0, w, h, 0, 0, 0, 0};
        const double hh = std::max(h, 4.0);
        t.P = {};
        for (int i = 0; i < 4; ++i) t.P[i * 8 + i] = std::pow(0.1 * hh, 2);
        t.P[4 * 8 + 4] = t.P[5 * 8 + 5] = std::pow(1.5 * hh, 2);
        t.P[6 * 8 + 6] = t.P[7 * 8 + 7] = std::pow(0.2 * hh, 2);
        t.votes[static_cast<int>(d->cls)] = d->score;
        t.last = *d;
        t.last_t = t.first_t = now;
        t.score = d->score;
        t.confirmed = cfg_.confirm_hits <= 1;
        tracks_.push_back(t);
    }

    // 6) deaths (time based)
    std::erase_if(tracks_, [&](const Track& t) {
        return t.confirmed ? now - t.last_t > cfg_.max_lost_s : now - t.first_t > cfg_.confirm_window_s;
    });

    std::vector<TrackOut> out;
    for (const auto& t : tracks_)
        if (t.confirmed && t.last_t == now) out.push_back({t.id, t.cls(), t.score, t.last.x0, t.last.y0, t.last.x1, t.last.y1});
    return out;
}

}  // namespace citylens::advanced_vision
