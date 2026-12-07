// Chronological unbalanced West Hydro load flow. Build with clang++ -O3 -std=c++17.
// prepare_minute_network.py supplies the radial tree and electrical parameters.
// Headerless little-endian binary64 arrays use rows and column order documented
// in minute-engine-columns.txt (network) and LN min/max, LL min/max (meters).
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <vector>

struct Phasor {
    double x=0, y=0;
    Phasor& operator+=(Phasor b) { x+=b.x; y+=b.y; return *this; }
};
inline Phasor operator+(Phasor a, Phasor b) { return {a.x+b.x,a.y+b.y}; }
inline Phasor operator-(Phasor a, Phasor b) { return {a.x-b.x,a.y-b.y}; }
inline Phasor operator-(Phasor a) { return {-a.x,-a.y}; }
inline Phasor operator*(Phasor a, double k) { return {a.x*k,a.y*k}; }
inline Phasor operator*(Phasor a, Phasor b) { return {a.x*b.x-a.y*b.y,a.x*b.y+a.y*b.x}; }
inline double norm2(Phasor a) { return a.x*a.x+a.y*a.y; }
inline double magnitude(Phasor a) { return std::sqrt(norm2(a)); }
inline Phasor conjugate(Phasor a) { return {a.x,-a.y}; }
inline Phasor load_current(Phasor power, Phasor voltage) {
    return voltage * conjugate(power) * (1./norm2(voltage));
}

using Wires = std::array<Phasor,4>;
inline void add(Wires& a, const Wires& b) {
    for (int k=0;k<4;k++) a[k]+=b[k];
}
inline void neutral_return(Wires& a) { a[3]=-(a[0]+a[1]+a[2]); }

struct Node {
    int parent,bank,feeder;
    Phasor z,zn;
    Wires current{}, voltage{};
    void forward(const Wires& up) {
        for (int k=0;k<3;k++) voltage[k]=up[k]-z*current[k];
        voltage[3]=up[3]-zn*current[3];
    }
    double loss_w() const {
        return z.x*(norm2(current[0])+norm2(current[1])+norm2(current[2]))+zn.x*norm2(current[3]);
    }
};
struct Transformer {
    Phasor series, excitation;
    double va;
    void read(std::istream& input) {
        input>>series.x>>series.y>>excitation.x>>excitation.y>>va;
    }
};
struct Bank : Transformer {
    int feeder,phase,primary_node;
    double vll, turns;
    Phasor shunt, common_z, leg_z;
    Wires primary_v{}, secondary_v{}, low_i{}, core_i{}, high_i{};
    bool split() const { return phase >= 0; }
    void high_current() {
        core_i={}; high_i={};
        if (split()) {
            core_i[phase]=(primary_v[phase]-primary_v[3])*shunt;
            high_i[phase]=(low_i[0]-low_i[1])*turns+core_i[phase];
        } else {
            for (int p=0;p<3;p++) {
                core_i[p]=(primary_v[p]-primary_v[3])*shunt;
                high_i[p]=low_i[p]*turns+core_i[p];
            }
        }
        neutral_return(core_i);
        neutral_return(high_i);
    }
    void secondary_voltage() {
        if (split()) {
            Phasor source=(primary_v[phase]-primary_v[3])*turns;
            Phasor common=(low_i[0]-low_i[1])*common_z;
            secondary_v[0]=source-common-low_i[0]*leg_z;
            secondary_v[1]=-source+common-low_i[1]*leg_z;
        } else {
            for (int k=0;k<3;k++)
                secondary_v[k]=(primary_v[k]-primary_v[3])*turns-low_i[k]*series;
        }
    }
    double winding_loss_w() const {
        if (split()) return leg_z.x*(norm2(low_i[0])+norm2(low_i[1]))+
                             common_z.x*norm2(low_i[0]-low_i[1]);
        return series.x*(norm2(low_i[0])+norm2(low_i[1])+norm2(low_i[2]));
    }
    double core_loss_w() const {
        double sum=0;
        for (int p=0;p<3;p++) sum+=((primary_v[p]-primary_v[3])*conjugate(core_i[p])).x;
        return sum;
    }
};
struct Meter {
    int bank, node,ev;
    double tan_phi;
    Phasor demand;
    Wires voltage{}, current{};
    void evaluate(bool split, const std::array<Phasor,4>& ports) {
        current={};
        if (split && demand.x>=0) {
            current[0]=load_current(demand*.6,voltage[0]-voltage[3]);
            current[1]=load_current(demand*.4,voltage[1]-voltage[3]);
        } else if (split) {
            current[0]=load_current(demand,voltage[0]-voltage[1]);
            current[1]=-current[0];
        } else if (ev) {
            for (int j=0;j<4;j++) {
                int a=j%3, b=(a+1)%3;
                Phasor pair=load_current(ports[j],voltage[a]-voltage[b]);
                current[a]+=pair;
                current[b]=current[b]-pair;
            }
        } else {
            for (int k=0;k<3;k++) current[k]=load_current(demand*(1./3),voltage[k]-voltage[3]);
        }
        neutral_return(current);
    }
};

std::array<double,4> voltage_extrema(const Wires& v, bool split) {
    double l0=norm2(v[0]-v[3]), l1=norm2(v[1]-v[3]), p0=norm2(v[0]-v[1]);
    double low=std::min(l0,l1), high=std::max(l0,l1), plow=p0, phigh=p0;
    if (!split) {
        double l2=norm2(v[2]-v[3]),p1=norm2(v[1]-v[2]),p2=norm2(v[2]-v[0]);
        low=std::min(low,l2); high=std::max(high,l2);
        plow=std::min(plow,std::min(p1,p2)); phigh=std::max(phigh,std::max(p1,p2));
    }
    return {std::sqrt(low),std::sqrt(high),std::sqrt(plow),std::sqrt(phigh)};
}
inline double update_voltage(Wires& old, const Wires& next) {
    double delta=0;
    for (int k=0;k<4;k++) delta=std::max(delta,norm2(old[k]-next[k]));
    old=next;
    return delta;
}
struct Feeder { Wires current{}; double customer_kw=0, core_w=0, winding_w=0, line_w=0; };

class Network {
public:
    int primary_count, min_tap, max_tap;
    double vll, step_pct, setpoint, half_band, vbase;
    Transformer station;
    std::vector<Node> nodes;
    std::vector<Bank> banks;
    std::vector<Meter> meters;
    std::array<Feeder,2> feeders;
    std::array<Phasor,4> ports;
    Wires nominal_source{}, source{}, bus{}, station_current{};

    explicit Network(std::istream& config) {
        int count, banks_n, meter_n;
        config>>count>>primary_count>>banks_n>>meter_n;
        config>>vll>>step_pct>>setpoint>>half_band>>min_tap>>max_tap;
        if (!config || count<=0 || count>500 || primary_count<=0 || primary_count>=count || banks_n!=18 || meter_n!=59)
            throw std::runtime_error("Invalid network dimensions");
        station.read(config);
        nodes.resize(count); banks.resize(banks_n); meters.resize(meter_n);
        vbase=vll/std::sqrt(3.);
        nominal_source={Phasor{vbase,0},Phasor{-.5*vbase,-vll/2},Phasor{-.5*vbase,vll/2},Phasor{}};
        for (int i=0;i<count;i++) {
            auto& n=nodes[i];
            config>>n.parent>>n.bank>>n.feeder>>n.z.x>>n.z.y>>n.zn.x>>n.zn.y;
            if (n.parent >= i || n.parent < -1 || n.feeder<0 || n.feeder>1 ||
                (i<primary_count ? n.bank!=-1 : (n.bank<0 || n.bank>=banks_n)))
                throw std::runtime_error("Invalid radial branch");
        }
        for (auto& b:banks) {
            config>>b.feeder>>b.phase>>b.primary_node>>b.vll; b.read(config);
            if (b.feeder<0 || b.feeder>1 || b.phase < -1 || b.phase>2 || b.primary_node<0 || b.primary_node>=primary_count)
                throw std::runtime_error("Invalid bank binding");
            b.turns=b.split() ? .5*b.vll/vbase : b.vll/vll;
            b.shunt=conjugate(b.excitation)*(1./(vbase*vbase*(b.split()?1:3)));
            b.common_z={b.series.x/8,b.series.y/5};
            b.leg_z={b.series.x/4,b.series.y/10};
            b.primary_v=nominal_source;
            b.secondary_voltage();
        }
        for (auto& m:meters) {
            config>>m.bank>>m.node>>m.ev>>m.tan_phi;
            if (m.bank<0 || m.bank>=banks_n || m.node<primary_count || m.node>=count || nodes[m.node].bank!=m.bank)
                throw std::runtime_error("Invalid meter binding");
            m.voltage=banks[m.bank].secondary_v;
        }
        if (!config) throw std::runtime_error("Truncated network configuration");
    }

    void solve(const double *kw,int tap) {
        source=nominal_source;
        for (int p=0;p<3;p++) source[p]=source[p]*(1+tap*step_pct/100.);
        for (size_t m=0;m<meters.size();m++) {
            auto& meter=meters[m];
            if (!std::isfinite(kw[m])) throw std::runtime_error("Nonfinite customer input");
            meter.demand={1000*kw[m],1000*std::max(0.,kw[m])*meter.tan_phi};
            if (meter.ev) {
                double sum=0;
                for (int j=0;j<4;j++) {
                    double port=kw[meters.size()+j];
                    if (!std::isfinite(port) || port<0) throw std::runtime_error("Invalid port load");
                    sum+=port;
                    ports[j]={1000*port,1000*port*meter.tan_phi};
                }
                if (std::abs(sum-kw[m])>.000005) throw std::runtime_error("EV ports do not reconcile");
            }
        }
        for (int iteration=0;iteration<80;iteration++) {
            for (auto& n:nodes) n.current={};
            for (auto& b:banks) b.low_i={};
            for (auto& f:feeders) f={};
            for (auto& m:meters) {
                auto& b=banks[m.bank];
                m.evaluate(b.split(),ports);
                add(b.low_i,m.current);
                add(nodes[m.node].current,m.current);
            }
            for (auto& b:banks) {
                b.high_current();
                add(nodes[b.primary_node].current,b.high_i);
                add(feeders[b.feeder].current,b.high_i);
            }
            for (int i=int(nodes.size())-1;i>=0;i--) {
                int parent=nodes[i].parent;
                if (parent >= 0) add(nodes[parent].current,nodes[i].current);
            }
            station_current=feeders[0].current;
            add(station_current,feeders[1].current);
            bus=source;
            for (int k=0;k<3;k++) bus[k]=bus[k]-station.series*station_current[k];
            for (int i=0;i<primary_count;i++) {
                auto& n=nodes[i]; n.forward(n.parent<0 ? bus : nodes[n.parent].voltage);
            }
            double delta=0;
            for (auto& b:banks) {
                delta=std::max(delta,update_voltage(b.primary_v,nodes[b.primary_node].voltage));
                b.secondary_voltage();
            }
            for (size_t i=primary_count;i<nodes.size();i++) {
                auto& n=nodes[i]; n.forward(n.parent<0 ? banks[n.bank].secondary_v : nodes[n.parent].voltage);
            }
            for (auto& m:meters) delta=std::max(delta,update_voltage(m.voltage,nodes[m.node].voltage));
            if (delta < 1e-14) return;  // squared RMS phasor residual, < 0.1 microvolt
        }
        throw std::runtime_error("Network did not converge");
    }

    std::array<double,26> record(int tap, int applied, int& next) {
        for (const auto& m:meters) feeders[banks[m.bank].feeder].customer_kw+=m.demand.x/1000;
        for (const auto& b:banks) {
            feeders[b.feeder].core_w+=b.core_loss_w();
            feeders[b.feeder].winding_w+=b.winding_loss_w();
        }
        for (const auto& n:nodes) feeders[n.feeder].line_w+=n.loss_w();
        Phasor input=station.excitation;
        double i_squared=0, max_i_squared=0;
        for (int k=0;k<3;k++) {
            input+=source[k]*conjugate(station_current[k]);
            i_squared+=norm2(station_current[k]);
            max_i_squared=std::max(max_i_squared,norm2(station_current[k]));
        }
        const auto bus_v=voltage_extrema(bus,false);
        double a=magnitude(bus[0]),b=magnitude(bus[1]),c=magnitude(bus[2]);
        double sense=(a+b+c)*40/vbase;
        next=sense<setpoint-half_band && tap<max_tap ? 1 :
             sense>setpoint+half_band && tap>min_tap ? -1 : 0;
        double winding=i_squared*station.series.x;
        double station_pct=100*std::sqrt(max_i_squared)*std::sqrt(3.)*vll/station.va;
        std::array<double,26> row={input.x/1000,input.y/1000,station.excitation.x/1000,winding/1000,
                station_pct,double(tap),double(applied),double(next),sense,a,b,c,bus_v[2],bus_v[3]};
        int j=14;
        double station_balance=(station.excitation.x+winding)/1000;
        for (const auto& f:feeders) {
            Phasor head{};
            for (int k=0;k<3;k++) head+=bus[k]*conjugate(f.current[k]);
            double balance=f.customer_kw+(f.line_w+f.core_w+f.winding_w)/1000;
            if (std::abs(head.x/1000-balance)>1e-6 || !std::isfinite(head.x))
                throw std::runtime_error("Feeder energy balance failed");
            station_balance+=head.x/1000;
            for (double v : {f.customer_kw,head.x/1000,head.y/1000,f.line_w/1000,
                             f.core_w/1000,f.winding_w/1000}) row[j++]=v;
        }
        if (std::abs(row[0]-station_balance)>1e-6 || !std::isfinite(row[0]))
            throw std::runtime_error("Station energy balance failed");
        return row;
    }
};

struct RatingCheck {
    std::string id, kind;
    int index;
    double phase_a, neutral_a;
    double max_fraction_squared = -1;
    size_t peak_minute = 0, over80 = 0, over100 = 0;

    void record(const Network& net, size_t minute) {
        if (index < 0) { max_fraction_squared = 0; return; }
        const Wires& amps = kind == "conductor" ? net.nodes[index].current :
                            kind == "service_transformer" ? net.banks[index].low_i : net.station_current;
        double f = std::max({norm2(amps[0]), norm2(amps[1]), norm2(amps[2])}) / (phase_a * phase_a);
        if (neutral_a > 0) f = std::max(f, norm2(amps[3]) / (neutral_a * neutral_a));
        if (f > max_fraction_squared) { max_fraction_squared = f; peak_minute = minute; }
        over80 += f > 0.64;
        over100 += f > 1.;
    }
};

int main(int argc, char** argv) {
    size_t total=0;
    try {
        if (argc!=5 && argc!=6 && argc!=8) throw std::runtime_error("usage: engine CONFIG LOADS.bin SERIES.bin VOLTAGES.bin [initial_tap [rating_spec rating_results]]");
        const std::uint16_t endian_probe=1;
        if (sizeof(double)!=8 || !std::numeric_limits<double>::is_iec559 ||
            *reinterpret_cast<const unsigned char*>(&endian_probe)!=1)
            throw std::runtime_error("Little-endian binary64 platform required");
        std::ifstream config(argv[1]);
        Network net(config);
        int tap=argc>=6 ? std::stoi(argv[5]) : 0, next=0;
        std::vector<RatingCheck> checks;
        if (argc==8) {
            std::ifstream spec(argv[6]);
            RatingCheck entry;
            while (spec >> entry.id >> entry.kind >> entry.index >> entry.phase_a >> entry.neutral_a) {
                bool valid = entry.kind == "conductor" ? entry.index >= -1 && entry.index < int(net.nodes.size()) :
                             entry.kind == "service_transformer" ? entry.index >= 0 && entry.index < int(net.banks.size()) :
                             entry.kind == "station_transformer" && entry.index == 0;
                if (!valid || entry.phase_a <= 0) throw std::runtime_error("Invalid rating record");
                checks.push_back(entry);
            }
            if (!spec.eof() || checks.empty()) throw std::runtime_error("Incomplete rating specification");
        }
        if (tap<net.min_tap || tap>net.max_tap) throw std::runtime_error("Initial tap outside travel limits");
        std::ifstream input(argv[2],std::ios::binary);
        std::ofstream series(argv[3],std::ios::binary), voltages(argv[4],std::ios::binary);
        if (!input || !series || !voltages) throw std::runtime_error("Unable to open input or outputs");
        size_t width=net.meters.size()+4, rows=std::filesystem::file_size(argv[2])/(width*sizeof(double));
        if (!rows || rows*width*sizeof(double)!=std::filesystem::file_size(argv[2]))
            throw std::runtime_error("Truncated or empty customer input matrix");
        std::vector<double> loads(width);
        std::vector<std::array<double,4>> volts(net.meters.size());
        for (;total<rows;total++) {
            input.read(reinterpret_cast<char*>(loads.data()),width*sizeof(double));
            if (!input) throw std::runtime_error("Minute input read failed");
            int applied=next; tap+=applied;
            net.solve(loads.data(),tap);
            auto values=net.record(tap,applied,next);
            for (auto& check : checks) check.record(net,total);
            for (size_t m=0;m<volts.size();m++)
                volts[m]=voltage_extrema(net.meters[m].voltage,net.banks[net.meters[m].bank].split());
            series.write(reinterpret_cast<const char*>(values.data()),values.size()*sizeof(double));
            voltages.write(reinterpret_cast<const char*>(volts.data()),volts.size()*sizeof(volts[0]));
            if (!series || !voltages) throw std::runtime_error("Minute output write failed");
            if ((total+1)%250000==0) std::cerr<<"Solved "<<total+1<<" minutes\n";
        }
        series.close(); voltages.close();
        if (!series || !voltages) throw std::runtime_error("Unable to flush results");
        if (argc==8) {
            std::ofstream results(argv[7]);
            results << "asset_id,asset_type,peak_minute,peak_loading_pct,minutes_above_80pct,minutes_above_nameplate\n" << std::setprecision(12);
            for (const auto& c : checks)
                results << c.id << ',' << c.kind << ',' << c.peak_minute << ',' << 100*std::sqrt(c.max_fraction_squared)
                        << ',' << c.over80 << ',' << c.over100 << '\n';
            results.close();
            if (!results) throw std::runtime_error("Could not write rating results");
        }
        std::cerr<<"Solved "<<total<<" chronological minutes; final tap "<<tap<<"\n";
    } catch (const std::exception& ex) {
        std::cerr<<"Failure at input row "<<total<<": "<<ex.what()<<"\n";
        return 1;
    }
}
