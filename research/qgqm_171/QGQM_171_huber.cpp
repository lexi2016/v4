// 120-day complete cases. Same score, MAD and convergence as 169, no shrinkage.
#include <algorithm>
#include <cmath>
#include <thread>
#include <vector>
#include <atomic>
using namespace std;
static double median(double *q,int n){
    int k=n/2; nth_element(q,q+k,q+n);
    return n%2?q[k]:.5*(q[k]+*max_element(q,q+k));
}
static bool solve(double x[][5],const double *w,int n,double *b){
    double a[4][5]={};
    for(int k=0;k<n;k++) for(int i=0;i<4;i++){
        double z=x[k][i]*w[k];
        for(int j=i;j<5;j++)a[i][j]+=z*x[k][j];
    }
    for(int i=0;i<4;i++)for(int j=0;j<i;j++)a[i][j]=a[j][i];
    for(int i=0;i<4;i++){
        int p=i;for(int k=i+1;k<4;k++)if(abs(a[k][i])>abs(a[p][i]))p=k;
        if(abs(a[p][i])<1e-14)return false;
        if(p!=i)for(int j=i;j<5;j++)swap(a[i][j],a[p][j]);
        for(int k=i+1;k<4;k++){
            double z=a[k][i]/a[i][i];
            for(int j=i;j<5;j++) a[k][j]-=z*a[i][j];
        }
    }
    for(int i=3;i>=0;i--){double z=a[i][4];for(int j=i+1;j<4;j++)z-=a[i][j]*b[j];b[i]=z/a[i][i];}
    return true;
}
static double fit(const double *s,const double *y,const double *r){
    double x[120][5],w[120],v[120],e[120],b[4]={},old[4],sum=0;
    int n=0;
    for(int i=0;i<120;i++){
        if(!isfinite(s[i])||!isfinite(y[i])||!isfinite(r[i]))continue;
        x[n][0]=1;x[n][1]=max(-s[i],0.);x[n][2]=max(s[i],0.);x[n][3]=r[i];x[n][4]=y[i];w[n++]=1;sum+=r[i];
    }
    if(n<20)return NAN;
    for(int i=0;i<n;i++)x[i][3]-=sum/n;
    if(!solve(x,w,n,b))return NAN;
    bool done=false;
    for(int t=0;t<=200;t++){
        for(int i=0;i<n;i++)v[i]=e[i]=x[i][4]-b[0]-x[i][1]*b[1]-x[i][2]*b[2]-x[i][3]*b[3];
        double m=median(v,n);
        for(int i=0;i<n;i++)v[i]=abs(e[i]-m);
        double c=1.345*max(1e-9,1.4826*median(v,n));
        for(int i=0;i<n;i++)w[i]=done?(abs(e[i])<=c):min(1.,c/max(abs(e[i]),1e-15));
        if(done)return solve(x,w,n,old)?b[1]:NAN;
        copy(b,b+4,old);
        if(!solve(x,w,n,b))return NAN;
        double err=0;for(int j=0;j<4;j++)err=max(err,abs(old[j]-b[j]));
        done=err<1e-8;
    }
    return NAN;
}
extern "C" void run(int n,int d,int a,int z,int jobs,const double *s,const double *y,const double *r,const double *eligible,double *out){
    atomic<int> cur(0);
    vector<thread> pool;
    for(int t=0;t<jobs;t++)pool.emplace_back([&](){
        for(int i=cur++;i<n;i=cur++){
            for(int j=a;j<z;j++){
                int k=i*d+j-120;
                out[i*(z-a)+j-a]=eligible[k+120]>0?fit(s+k,y+k,r+k):NAN;
            }
        }
    });
    for(auto &t:pool)t.join();
}
