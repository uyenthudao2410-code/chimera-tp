/* Registered numerical kernels for the local GTX reactor (PTX compute_75). */
extern "C" __global__ void residue_gemm(const int *a, const int *bt, const int *mods, int *out,
                                        int rows, int cols, int words, int mod_count) {
    int id = blockIdx.x*blockDim.x+threadIdx.x;
    if (id >= rows*cols*mod_count) return;
    int plane=id/(rows*cols), row=(id/cols)%rows, col=id%cols;
    int acc=0;
    for (int k=0;k<words;k++) {
        int x=a[(plane*rows+row)*words+k], y=bt[(plane*cols+col)*words+k];
        asm("dp4a.s32.s32 %0, %1, %2, %3;" : "=r"(acc) : "r"(x),"r"(y),"r"(acc));
    }
    out[id]=acc%mods[plane];
}

extern "C" __global__ void ntt_batch(const unsigned *input, const unsigned *powers, unsigned *out,
                                     int n, int logn, unsigned scale) {
    __shared__ unsigned s[256];
    const unsigned p=998244353;
    unsigned i=threadIdx.x, base=blockIdx.x*n;
    unsigned reversed=__brev(i)>>(32-logn);
    s[reversed]=input[base+i];
    __syncthreads();
    for (unsigned h=1;h<(unsigned)n;h*=2) {
        if (i<(unsigned)n/2) {
            unsigned j=i%h, offset=(i/h)*2*h+j, u=s[offset];
            unsigned v=(unsigned)(((unsigned long long)s[offset+h]*powers[j*n/(2*h)])%p);
            unsigned sum=u+v, diff=u+p-v;
            s[offset]=sum>=p?sum-p:sum;
            s[offset+h]=diff>=p?diff-p:diff;
        }
        __syncthreads();
    }
    out[base+i]=(unsigned)(((unsigned long long)s[i]*scale)%p);
}

__device__ bool intersects(const float *box,const float *ray) {
    float near=0, far=3.4028234e38f;
    for (int d=0;d<3;d++) {
        if (ray[3+d]==0) {
            if (ray[d]<box[d] || ray[d]>box[3+d]) return false;
        } else {
            float a=(box[d]-ray[d])/ray[3+d], b=(box[3+d]-ray[d])/ray[3+d];
            near=fmaxf(near,fminf(a,b));
            far=fminf(far,fmaxf(a,b));
            if (near>far) return false;
        }
    }
    return true;
}

extern "C" __global__ void ray_bvh(const float *tree,const float *rays,int *out,int leaves,int count) {
    int id=blockIdx.x*blockDim.x+threadIdx.x;
    if (id>=count) return;
    int stack[18], top=1, hits=0;
    stack[0]=1;
    while (top) {
        int i=stack[--top];
        if (!intersects(tree+6*i,rays+6*id)) continue;
        if (i>=leaves) hits++;
        else { stack[top++]=2*i; stack[top++]=2*i+1; }
    }
    out[id]=hits;
}

__device__ int bitllr(const int *ch,unsigned u,int phi,int n) {
    int l[32], partial[16];
    for (int k=0;k<n;k++) l[k]=ch[k];
    int offset=0;
    for (int h=n/2;h;h/=2) {
        if (phi<offset+h) {
            for (int j=0;j<h;j++) {
                int a=l[j],b=l[j+h],v=min(abs(a),abs(b));
                l[j]=((a<0) != (b<0)) ? -v : v;
            }
        } else {
            for (int j=0;j<h;j++) partial[j]=(u>>(offset+j))&1;
            for (int step=1;step<h;step*=2)
                for (int j=0;j<h;j++) if (!(j&step)) partial[j]^=partial[j+step];
            for (int j=0;j<h;j++) l[j]=l[j+h]+(partial[j]?-l[j]:l[j]);
            offset+=h;
        }
    }
    return l[0];
}

extern "C" __global__ void polar_scl(const int *channels,unsigned *out,int n,unsigned info,int width,int count) {
    int frame=blockIdx.x*blockDim.x+threadIdx.x;
    if (frame>=count) return;
    unsigned paths[4]={0}, cp[8];
    int costs[4]={0}, cc[8], active=1;
    for (int phi=0;phi<n;phi++) {
        int len=0;
        for (int p=0;p<active;p++) {
            int llr=bitllr(channels+frame*n,paths[p],phi,n);
            int choices=1+((info>>phi)&1);
            for (int b=0;b<choices;b++) {
                cp[len]=paths[p]|((unsigned)b<<phi);
                cc[len++]=costs[p]+(b != (llr<0) ? abs(llr):0);
            }
        }
        active=min(width,len);
        for (int i=0;i<active;i++) {
            int best=i;
            for (int j=i+1;j<len;j++)
                if (cc[j]<cc[best] || (cc[j]==cc[best] && cp[j]<cp[best])) best=j;
            paths[i]=cp[best]; costs[i]=cc[best];
            cp[best]=cp[i]; cc[best]=cc[i];
        }
    }
    out[frame]=paths[0]&info;
}
