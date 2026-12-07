/* Pilot only: conservative finite-volume tank, bottom(0) to top(N-1).
 * No fast-math: all energy paths are recorded before conservative mixing. */
#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#define MAX_NODES 80
#define NF 32
#define NS 38
#define CP 4186.0

typedef struct {
    int nodes, substeps;
    double capacity_L, rated_BTU_h, eta, ua_W_K;
    double sensor_fraction, heated_fraction, jet_fraction, flue_fraction;
    double aspect_ratio, conductivity_W_m_K;
} Params;

typedef struct {
    int m, sensor_lo, sensor_hi, jet_n;
    double node_L, node_C, ua[MAX_NODES], hw[MAX_NODES];
    double conductance, sensor_alpha, firing_W;
} Geometry;

int tank_geometry(const Params *p, double *out) {
    if (p->nodes<1 || p->nodes>MAX_NODES || p->substeps<1 || p->capacity_L<=0 ||
        p->aspect_ratio<=0 || p->heated_fraction<=0 || p->heated_fraction>1 ||
        p->jet_fraction<0 || p->jet_fraction>1 || p->flue_fraction<0 || p->flue_fraction>1 ||
        p->sensor_fraction<0 || p->sensor_fraction>1 || p->eta<0 || p->eta>1 ||
        p->ua_W_K<0 || p->rated_BTU_h<0 || p->conductivity_W_m_K<0) return -1;
    int m=p->nodes;
    double D=cbrt(4.*p->capacity_L/1000./(3.14159265358979323846*p->aspect_ratio));
    double H=p->aspect_ratio*D, A=3.14159265358979323846*D*D/4.;
    double side=3.14159265358979323846*D*H;
    out[0]=D;out[1]=H;out[2]=A;
    for(int j=0;j<m;j++) {
        double area=side/m + (j==0?A:0.) + (j==m-1?A:0.);
        out[3+j]=p->ua_W_K*area/(side+2.*A);
        double lo=(double)j/m, hi=(double)(j+1)/m;
        double overlap=fmax(0.,fmin(hi,p->heated_fraction)-lo);
        out[3+m+j]=(1.-p->flue_fraction)*overlap/p->heated_fraction+p->flue_fraction/m;
    }
    out[3+2*m]=m>1?p->conductivity_W_m_K*A/(H/m):0.;
    return 0;
}

static int prepare(const Params *p, Geometry *g) {
    double data[3+2*MAX_NODES+1];
    if(tank_geometry(p,data))return -1;
    int m=p->nodes;g->m=m;g->node_L=p->capacity_L/m;g->node_C=g->node_L*CP;
    for(int j=0;j<m;j++){g->ua[j]=data[3+j];g->hw[j]=data[3+m+j];}
    g->conductance=data[3+2*m];g->firing_W=p->rated_BTU_h*1055.05585262/3600.;
    double z=p->sensor_fraction*m-.5;
    if(z<=0){g->sensor_lo=0;g->sensor_hi=0;g->sensor_alpha=0;}
    else if(z>=m-1){g->sensor_lo=m-1;g->sensor_hi=m-1;g->sensor_alpha=0;}
    else{g->sensor_lo=(int)floor(z);g->sensor_hi=g->sensor_lo+1;g->sensor_alpha=z-g->sensor_lo;}
    /* Assessment grids use exact20/40% boundaries. Reject silently rounded zones. */
    double jet=p->jet_fraction*m;
    if(p->jet_fraction>0 && fabs(jet-round(jet))>1e-8)return -2;
    g->jet_n=(int)round(jet);
    return 0;
}

/* Pooled adjacent violators, equal-volume nodes. Conserves sum(T). */
void tank_inversion_mix(int m, double *T) {
    double means[MAX_NODES];int counts[MAX_NODES],k=0;
    for(int j=0;j<m;j++){
        means[k]=T[j];counts[k]=1;k++;
        while(k>1 && means[k-2]>means[k-1]){
            int n=counts[k-2]+counts[k-1];
            means[k-2]=(means[k-2]*counts[k-2]+means[k-1]*counts[k-1])/n;
            counts[k-2]=n;k--;
        }
    }
    int j=0;
    for(int q=0;q<k;q++)for(int r=0;r<counts[q];r++)T[j++]=means[q];
}

static double sense(const Geometry*g,const double*T){
    return T[g->sensor_lo]*(1.-g->sensor_alpha)+T[g->sensor_hi]*g->sensor_alpha;
}

static void mix(double target,double tank,double inlet,double*frac,double*delivery){
    double f=tank==inlet?0.:(target-inlet)/(tank-inlet);
    if(f<0)f=0;if(f>1)f=1;
    *frac=f;*delivery=f*tank+(1.-f)*inlet;
}

/* d: gasJ, standbyJ, drawJ, storageJ, residualJ, drawL, del40, del30,
 * max diagonal Euler factor, sensor-before, outlet-before. */
static int step(const Params*p,const Geometry*g,double*T,int*burner,double q40,
                double q30,double direct,double air,double inlet,double dt,double*d){
    int m=g->m;double sensor=sense(g,T),top=T[m-1];
    if(sensor<=55)*burner=1;else if(sensor>=60)*burner=0;
    double f40,del40,f30,del30;mix(40,top,inlet,&f40,&del40);mix(30,top,inlet,&f30,&del30);
    double flow=(q40*f40+q30*f30+direct)/60.; /* L/s */
    double gas=(*burner?g->firing_W:0.)*dt,loss=0.,before=0.,after=0.,next[MAX_NODES],factor=0.;
    double heatdraw=CP*flow*dt*(top-inlet);
    for(int j=0;j<m;j++){
        before+=T[j];double ambient=g->ua[j]*(T[j]-air)*dt;loss+=ambient;
        double conduction=0.;int neighbors=0;
        if(j>0){conduction+=g->conductance*(T[j-1]-T[j])*dt;neighbors++;}
        if(j<m-1){conduction+=g->conductance*(T[j+1]-T[j])*dt;neighbors++;}
        double adv=CP*flow*dt*((j==0?inlet:T[j-1])-T[j]);
        next[j]=T[j]+(p->eta*gas*g->hw[j]-ambient+conduction+adv)/g->node_C;
        double a=(CP*flow+g->ua[j]+neighbors*g->conductance)*dt/g->node_C;
        if(a>factor)factor=a;
    }
    if(factor>1.+1e-12)return -3; /* positivity bound, stronger than linear stability */
    if(flow>0 && g->jet_n>1){
        double mean=0.;for(int j=0;j<g->jet_n;j++)mean+=next[j];mean/=g->jet_n;
        for(int j=0;j<g->jet_n;j++)next[j]=mean;
    }
    tank_inversion_mix(m,next);
    for(int j=0;j<m;j++){if(!isfinite(next[j]))return -4;T[j]=next[j];after+=T[j];}
    double storage=g->node_C*(after-before);
    d[0]=gas;d[1]=loss;d[2]=heatdraw;d[3]=storage;
    d[4]=storage-(p->eta*gas-loss-heatdraw);d[5]=flow*dt;
    d[6]=q40>0?del40:NAN;d[7]=q30>0?del30:NAN;d[8]=factor;d[9]=sensor;d[10]=top;
    d[11]=q40*f40/60.*dt;d[12]=q30*f30/60.*dt;
    return 0;
}

int tank_step(const Params*p,double*T,int*burner,double q40,double q30,double direct,
              double air,double inlet,double dt,double*d){
    Geometry g;int r=prepare(p,&g);if(r)return r;
    return step(p,&g,T,burner,q40,q30,direct,air,inlet,dt,d);
}

/* out is row-major NF x n (optional); node_history is (n+1) x nodes (optional).
 * summary keys are declared in the Python binding, all durations in minutes. */
int tank_run(size_t n,const double*q40,const double*q30,const double*direct,
             const double*air,const double*inlet,const Params*p,const double*initial,
             int initial_burner,double*out,double*final,double*s,double*node_history,uint8_t*substep_burner,
             int checkpoint_stride,double*checkpoints,uint8_t*checkpoint_burner){
    Geometry g;int r=prepare(p,&g);if(r)return r;
    memset(s,0,NS*sizeof(double));double T[MAX_NODES];int m=g.m,burner=initial_burner;
    for(int j=0;j<m;j++)T[j]=initial?initial[j]:60.;
    s[0]=(double)n;s[17]=s[18]=s[19]=INFINITY;s[20]=-INFINITY;
    double initialsum=0.;for(int j=0;j<m;j++){initialsum+=T[j];if(node_history)node_history[j]=T[j];}
    size_t checkpoint_row=0;
    if(checkpoints){for(int j=0;j<m;j++)checkpoints[j]=T[j];checkpoint_burner[0]=(uint8_t)burner;checkpoint_row=1;}
    double dt=60./p->substeps,dtmin=dt/60.;
    for(size_t i=0;i<n;i++){
        double v[NF]={0},sum=0.;for(int j=0;j<m;j++)sum+=T[j];
        v[0]=T[m-1];v[2]=sense(&g,T);v[3]=sum/m;v[5]=v[10]=INFINITY;
        v[28]=v[29]=sum/m;v[30]=v[31]=T[m-1];
        int miss40=0,mat40=0,sev40=0,cold40=0,miss30=0,mat30=0;
        for(int sub=0;sub<p->substeps;sub++){
            double d[13];r=step(p,&g,T,&burner,q40[i],q30[i],direct[i],air[i],inlet[i],dt,d);
            if(r)return r;
            if(substep_burner)substep_burner[i*p->substeps+sub]=(uint8_t)burner;
            if(sub==0)v[26]=burner;v[27]=burner;
            v[22]+=d[11];v[23]+=d[12];v[24]+=d[10]*dtmin;
            double submean=0.;for(int j=0;j<m;j++)submean+=T[j];submean/=m;
            if(submean<v[28])v[28]=submean;if(submean>v[29])v[29]=submean;
            if(T[m-1]<v[30])v[30]=T[m-1];if(T[m-1]>v[31])v[31]=T[m-1];
            v[14]+=d[0]/1e9;v[15]+=d[5];v[16]+=d[1]/1000.;v[17]+=d[2]/1000.;
            v[18]+=d[3]/1000.;v[19]+=d[4]/1000.;v[21]+=burner*dtmin;
            if(fabs(d[4])>s[31])s[31]=fabs(d[4]);if(d[8]>s[32])s[32]=d[8];
            s[33]+=d[0];s[34]+=d[1];s[35]+=d[2];
            if(q40[i]>0){
                double del=d[6];v[4]+=del*dtmin;if(del<v[5])v[5]=del;
                if(del<40.-1e-9){v[6]+=dtmin;miss40=1;v[8]+=q40[i]*dtmin*(40.-del);}
                if(del<39.5){v[7]+=dtmin;mat40=1;}if(del<35)sev40=1;if(del<30)cold40=1;
            }
            if(q30[i]>0){
                double del=d[7];v[9]+=del*dtmin;if(del<v[10])v[10]=del;
                if(del<30.-1e-9){v[11]+=dtmin;miss30=1;v[13]+=q30[i]*dtmin*(30.-del);}
                if(del<29.5){v[12]+=dtmin;mat30=1;}
            }
            for(int j=0;j<m;j++){if(T[j]<s[19])s[19]=T[j];if(T[j]>s[20])s[20]=T[j];}
        }
        v[1]=T[m-1];sum=0.;for(int j=0;j<m;j++){sum+=T[j];if(node_history)node_history[(i+1)*m+j]=T[j];}
        v[20]=sum/m;v[25]=sense(&g,T);
        if(checkpoints && checkpoint_stride>0 && (((i+1)%checkpoint_stride)==0 || i+1==n)){
            for(int j=0;j<m;j++)checkpoints[checkpoint_row*m+j]=T[j];
            checkpoint_burner[checkpoint_row]=(uint8_t)burner;checkpoint_row++;
        }
        if(q40[i]<=0)v[4]=v[5]=NAN;
        if(q30[i]<=0)v[9]=v[10]=NAN;
        if(out)for(int j=0;j<NF;j++)out[j*n+i]=v[j];
        if(q40[i]>0){s[1]++;s[3]+=miss40;s[4]+=mat40;s[5]+=sev40;s[6]+=cold40;
            s[9]+=v[6];s[10]+=v[7];s[13]+=q40[i];s[15]+=v[8];
            if(v[5]<s[17])s[17]=v[5];if(v[4]<39.5)s[27]++;if(v[4]<35)s[28]++;}
        if(q30[i]>0){s[2]++;s[7]+=miss30;s[8]+=mat30;s[11]+=v[11];s[12]+=v[12];
            s[14]+=q30[i];s[16]+=v[13];if(v[10]<s[18])s[18]=v[10];if(v[9]<29.5)s[29]++;}
        s[21]+=v[14];s[22]+=v[15];s[23]+=v[16];s[24]+=v[17];s[26]+=v[21];s[30]+=v[19];
    }
    double sum=0.;for(int j=0;j<m;j++){sum+=T[j];if(final)final[j]=T[j];}
    s[25]=g.node_C*(sum-initialsum)/1000.;
    s[36]=s[25]-(p->eta*s[33]-s[34]-s[35])/1000.;
    s[37]=burner;
    return 0;
}
